"""Grounded answer generation.

The Gemini generator is the production path. The extractive generator is the
offline path: it quotes retrieved sentences and never adds unsupported facts.
Both paths attach the chunks they used and refuse when those chunks do not
contain the answer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol

from contextly.config import Settings
from contextly.domain import RetrievedChunk
from contextly.generation.guard import CitationCheck, check_citations
from contextly.generation.llm import ChatClient, Message, OpenAICompatibleClient, ResilientChat
from contextly.logs import get_logger
from contextly.prompts import Prompt, load_prompt
from contextly.registry import Registry
from contextly.resilience import Budget, BudgetExceeded, CircuitOpen, RetriesExhausted
from contextly.text import query_coverage, sentences

logger = get_logger(__name__)

NO_INFORMATION = "No. The indexed documents do not contain information about that."
_FENCE = re.compile(r"<\s*/?\s*document\b[^>]*>", re.IGNORECASE)

@dataclass
class GeneratedAnswer:
    text: str
    used_ids: list[str]
    prompt: str = ""
    meta: dict[str, str] = field(default_factory=dict)


class Generator(Protocol):
    name: str

    def generate(self, question: str, chunks: list[RetrievedChunk]) -> GeneratedAnswer: ...


class ExtractiveGenerator:
    name = "extractive"

    def generate(self, question: str, chunks: list[RetrievedChunk]) -> GeneratedAnswer:
        if not chunks:
            return GeneratedAnswer(NO_INFORMATION, [])
        ranked: list[tuple[float, str, RetrievedChunk]] = []
        for chunk in chunks:
            for sentence in sentences(_body(chunk.text)):
                coverage = query_coverage(question, sentence)
                if coverage >= 0.34:
                    ranked.append((coverage, sentence, chunk))
        ranked.sort(key=lambda item: item[0], reverse=True)
        if not ranked:
            return GeneratedAnswer(NO_INFORMATION, [])
        chosen: list[str] = []
        used_ids: list[str] = []
        seen: set[str] = set()
        for _score, sentence, chunk in ranked:
            if sentence in seen:
                continue
            seen.add(sentence)
            chosen.append(_cite(sentence, chunk.citation))
            if chunk.id not in used_ids:
                used_ids.append(chunk.id)
            if len(chosen) == 3:
                break
        return GeneratedAnswer(" ".join(chosen), used_ids)


class GeminiGenerator:
    """Model-written answers that must pass the citation guard.

    Flow: generate, verify citations, re-ask once listing the problems, and
    fall back to the extractive generator if the answer still fails. Budget
    exhaustion, an open circuit, or exhausted retries also degrade to the
    extractive answer instead of failing the request. `meta` records which
    path ran, plus token use and cost.
    """

    name = "gemini"

    def __init__(
        self,
        settings: Settings,
        prompt: Prompt | None = None,
        client: ChatClient | None = None,
    ) -> None:
        self.prompt = prompt or load_prompt(settings.answer_prompt)
        self._chat = ResilientChat(client or OpenAICompatibleClient(settings), settings)
        self._fallback = ExtractiveGenerator()

    def generate(self, question: str, chunks: list[RetrievedChunk]) -> GeneratedAnswer:
        prompt_ref = f"{self.prompt.id}#{self.prompt.fingerprint}"
        if not chunks:
            return GeneratedAnswer(NO_INFORMATION, [], prompt_ref, {"guard": "no-context"})
        budget = self._chat.new_budget()
        messages: list[Message] = [
            {"role": "system", "content": self.prompt.system},
            {"role": "user", "content": self.prompt.render_user(context=format_context(chunks, self.prompt.context_format), question=question)},
        ]
        try:
            outcome = "ok"
            text = self._chat.complete(messages, budget).text or NO_INFORMATION
            check = None if declines(text) else check_citations(text, chunks)
            if check is not None and not check.ok and self.prompt.retry:
                outcome = "retried"
                messages += [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": self.prompt.retry.format(problems=_problems(check))},
                ]
                text = self._chat.complete(messages, budget).text or NO_INFORMATION
                check = None if declines(text) else check_citations(text, chunks)
        except (BudgetExceeded, CircuitOpen, RetriesExhausted) as exc:
            return self._degrade(question, chunks, prompt_ref, f"degraded:{type(exc).__name__}", budget)
        except Exception as exc:
            logger.exception("answer.model_failed", generator=self.name)
            return self._degrade(question, chunks, prompt_ref, f"degraded:{type(exc).__name__}", budget)
        meta = _usage(budget)
        if check is None:
            return GeneratedAnswer(NO_INFORMATION, [], prompt_ref, {**meta, "guard": outcome})
        if not check.ok:
            return self._degrade(question, chunks, prompt_ref, "fallback", budget)
        return GeneratedAnswer(check.text, check.used_ids, prompt_ref, {**meta, "guard": outcome})

    def _degrade(
        self, question: str, chunks: list[RetrievedChunk], prompt_ref: str, reason: str, budget: Budget
    ) -> GeneratedAnswer:
        logger.warning("answer.degraded", generator=self.name, reason=reason, tokens=budget.tokens_used)
        answer = self._fallback.generate(question, chunks)
        answer.prompt = prompt_ref
        answer.meta = {**_usage(budget), "guard": reason}
        return answer


GENERATORS: Registry[Generator] = Registry("generator")
GENERATORS.register("extractive", lambda settings: ExtractiveGenerator())
GENERATORS.register("gemini", lambda settings: GeminiGenerator(settings))


def build_generator(settings: Settings) -> Generator:
    return GENERATORS.build(settings.resolved_generator(), settings)


def format_context(chunks: list[RetrievedChunk], style: str = "plain") -> str:
    """`fenced` wraps each chunk in a <document> tag whose body cannot close the tag early."""
    if style != "fenced":
        return "\n\n".join(f"[{chunk.citation}]\n{chunk.text}" for chunk in chunks)
    blocks = []
    for chunk in chunks:
        body = chunk.text
        while _FENCE.search(body):
            body = _FENCE.sub("", body)
        cite = chunk.citation
        while _FENCE.search(cite):
            cite = _FENCE.sub("", cite)
        cite = cite.replace("&", "&amp;").replace('"', "'").replace("<", "&lt;").replace(">", "&gt;")
        blocks.append(f'<document cite="[{cite}]">\n{body}\n</document>')
    return "\n\n".join(blocks)


def _problems(check: CitationCheck) -> str:
    parts = []
    if check.invalid:
        parts.append("these citations name documents you were not given: " + ", ".join(check.invalid))
    if check.uncited:
        parts.append("these sentences have no citation: " + " | ".join(check.uncited[:5]))
    if not check.used_ids and not parts:
        parts.append("the answer cites no document")
    return "; ".join(parts)


def _usage(budget: Budget) -> dict[str, str]:
    return {
        "llm_calls": str(len(budget.calls)),
        "tokens": str(budget.tokens_used),
        "cost_usd": f"{budget.cost_usd:.6f}",
    }


def declines(answer: str) -> bool:
    """True when the reply says the documents do not contain the answer."""
    text = " ".join(answer.lower().split())
    if text == NO_INFORMATION.lower() or text.startswith("no. the indexed documents"):
        return True
    markers = (
        "do not contain information",
        "does not contain information",
        "don't contain information",
        "do not have that information",
        "don't have that information",
        "not in the indexed documents",
        "not in the documents",
    )
    return any(marker in text for marker in markers)


def _cite(sentence: str, citation: str) -> str:
    trimmed = sentence.rstrip()
    if trimmed.endswith((".", "!", "?")):
        return f"{trimmed[:-1]} [{citation}]{trimmed[-1]}"
    return f"{trimmed} [{citation}]"


def _body(text: str) -> str:
    if text.startswith("[") and "]\n" in text[:300]:
        return text.split("]\n", 1)[1]
    return text
