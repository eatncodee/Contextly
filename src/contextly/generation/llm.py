"""The chat-model seam, with timeouts, retries, a circuit breaker, and a budget.

Generators call `ResilientChat.complete`. It reserves budget before each
call, retries transient errors with jittered backoff, trips a breaker after
repeated failures, and charges real usage after a success. Tests swap the
raw client for a fake that implements `ChatClient`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from contextly.config import Settings
from contextly.logs import get_logger
from contextly.resilience import (
    Budget,
    CircuitBreaker,
    RetryPolicy,
    TransientError,
    call_with_retry,
    estimate_tokens,
)

logger = get_logger(__name__)

Message = dict[str, str]


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int


class ChatClient(Protocol):
    def complete(self, messages: list[Message], max_tokens: int) -> Completion: ...


class OpenAICompatibleClient:
    """Gemini through its OpenAI-compatible endpoint. SDK retries are off; `ResilientChat` owns them."""

    def __init__(self, settings: Settings) -> None:
        if not settings.gemini_api_key:
            raise ValueError("GEMINI_API_KEY is required for the gemini generator")
        import openai

        self._openai = openai
        self._model = settings.chat_model
        self._client = openai.OpenAI(
            api_key=settings.gemini_api_key,
            base_url=settings.gemini_base_url,
            timeout=settings.llm_timeout_s,
            max_retries=0,
        )

    def complete(self, messages: list[Message], max_tokens: int) -> Completion:
        errors = self._openai
        try:
            response = self._client.chat.completions.create(
                model=self._model,
                temperature=0.2,
                max_tokens=max_tokens,
                messages=messages,  # type: ignore[arg-type]
            )
        except (errors.RateLimitError, errors.APITimeoutError, errors.APIConnectionError, errors.InternalServerError) as exc:
            raise TransientError(str(exc)) from exc
        usage = response.usage
        if not response.choices:
            # Not transient: an empty completion is a model-side defect, and
            # counting it would trip the breaker for every tenant.
            raise RuntimeError("model returned no choices")
        text = (response.choices[0].message.content or "").strip()
        prompt_text = "".join(message["content"] for message in messages)
        return Completion(
            text=text,
            input_tokens=usage.prompt_tokens if usage else estimate_tokens(prompt_text),
            output_tokens=usage.completion_tokens if usage else estimate_tokens(text),
        )


class ResilientChat:
    def __init__(self, client: ChatClient, settings: Settings, breaker: CircuitBreaker | None = None) -> None:
        self._client = client
        self._settings = settings
        self._policy = RetryPolicy(max_attempts=settings.llm_max_attempts)
        self.breaker = breaker or CircuitBreaker(settings.breaker_failures, settings.breaker_reset_s)

    def new_budget(self) -> Budget:
        return Budget(
            max_tokens=self._settings.max_request_tokens,
            max_cost_usd=self._settings.max_request_cost_usd,
            input_cost_per_mtok=self._settings.input_cost_per_mtok,
            output_cost_per_mtok=self._settings.output_cost_per_mtok,
        )

    def complete(self, messages: list[Message], budget: Budget) -> Completion:
        max_tokens = self._settings.max_output_tokens
        budget.reserve(estimate_tokens("".join(m["content"] for m in messages)), max_tokens)

        def attempt() -> Completion:
            return self.breaker.call(lambda: self._client.complete(messages, max_tokens))

        completion = call_with_retry(
            attempt,
            self._policy,
            on_retry=lambda number, exc: logger.warning("llm.retry", attempt=number, error_type=type(exc).__name__),
        )
        budget.charge(completion.input_tokens, completion.output_tokens)
        return completion
