"""Turn a user message plus conversation history into standalone research questions.

`heuristic` works offline: it resolves a follow-up that leans on a pronoun by
carrying the previous question's subject forward, and splits a compound
message into at most `max_parts` questions. `gemini` asks the chat model for
the same plan as JSON and falls back to the heuristic plan on any failure.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Protocol

from contextly.agent.memory import Turn
from contextly.config import Settings
from contextly.logs import get_logger
from contextly.prompts import load_prompt
from contextly.registry import Registry
from contextly.text import content_tokens, json_strings, tokenize

logger = get_logger(__name__)

_SPLIT = re.compile(r"\?\s+|;\s+|,?\s+and also\s+|\.\s+also,?\s+", re.IGNORECASE)
_ANAPHORA = frozenset({"it", "its", "they", "them", "their", "this", "that", "these", "those", "one"})


class Planner(Protocol):
    name: str

    def plan(self, message: str, history: Sequence[Turn]) -> list[str]: ...


class HeuristicPlanner:
    name = "heuristic"

    def __init__(self, max_parts: int = 3) -> None:
        self.max_parts = max_parts

    def plan(self, message: str, history: Sequence[Turn]) -> list[str]:
        parts = [part.strip(" ?.") for part in _SPLIT.split(message.strip()) if content_tokens(part)]
        parts = parts[: self.max_parts] or [message.strip()]
        topic = _topic(history)
        resolved = [self._resolve(part, topic) for part in parts]
        return [part if part.endswith("?") else f"{part}?" for part in resolved]

    @staticmethod
    def _resolve(question: str, topic: str | None) -> str:
        if topic is None or not (_ANAPHORA & set(tokenize(question))):
            return question
        return f"{question} (about: {topic})"


class GeminiPlanner:
    name = "gemini"

    def __init__(self, settings: Settings) -> None:
        from contextly.generation.llm import OpenAICompatibleClient, ResilientChat

        self._chat = ResilientChat(OpenAICompatibleClient(settings), settings)
        self._prompt = load_prompt("plan@v1")
        self._fallback = HeuristicPlanner()

    def plan(self, message: str, history: Sequence[Turn]) -> list[str]:
        transcript = "\n".join(f"{turn.role}: {turn.content}" for turn in history[-4:]) or "(none)"
        try:
            reply = self._chat.complete(
                [
                    {"role": "system", "content": self._prompt.system},
                    {"role": "user", "content": self._prompt.render_user(history=transcript, message=message)},
                ],
                self._chat.new_budget(),
            ).text
            questions = json_strings(reply, "questions")[:3]
        except Exception:
            logger.exception("agent.planner_failed", planner=self.name)
            questions = []
        return questions or self._fallback.plan(message, history)


def _topic(history: Sequence[Turn]) -> str | None:
    """What a pronoun most likely points at: the section the last answer cited.

    A declined turn has no citations, so scanning back for the last *cited*
    assistant answer keeps the subject instead of falling onto the declined
    question. When no cited answer exists (or its title is empty), fall back
    to the three most specific non-anaphora words of the user question that
    answer responded to.
    """
    cited_at: int | None = None
    for index in range(len(history) - 1, -1, -1):
        turn = history[index]
        if turn.role != "assistant" or not turn.citations:
            continue
        cited_at = index
        title = str(turn.citations[0].get("section_title") or "").strip()
        if title and title.lower() != "document":
            return title
        break
    start = cited_at if cited_at is not None else len(history)
    for turn in reversed(history[:start]):
        if turn.role != "user":
            continue
        words = [
            word
            for word in sorted(content_tokens(turn.content), key=len, reverse=True)
            if word not in _ANAPHORA
        ][:3]
        if words:
            return " ".join(words)
    return None


PLANNERS: Registry[Planner] = Registry("planner")
PLANNERS.register("heuristic", lambda settings: HeuristicPlanner())
PLANNERS.register("gemini", lambda settings: GeminiPlanner(settings))


def build_planner(settings: Settings) -> Planner:
    name = settings.agent_planner
    if name == "auto":
        name = "gemini" if settings.gemini_api_key else "heuristic"
    return PLANNERS.build(name, settings)
