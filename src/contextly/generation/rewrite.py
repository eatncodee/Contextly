"""Query rewrite before the ANN probe.

The original question is always kept. Variants are extra probes. Reranking
still uses the question the user asked.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Protocol

from contextly.config import Settings
from contextly.prompts import load_prompt
from contextly.registry import Registry
from contextly.text import content_tokens, json_strings

_CLAUSE = re.compile(r"\s+(?:and|or)\s+|;\s*", re.IGNORECASE)


class QueryRewriter(Protocol):
    name: str

    def rewrite(self, question: str) -> list[str]:
        """Return search strings. The first entry is the original question."""


REWRITERS: Registry[QueryRewriter] = Registry("query rewrite")


def register_rewriter(name: str, builder: Callable[[Settings], QueryRewriter]) -> None:
    REWRITERS.register(name, builder)


def build_rewriter(settings: Settings) -> QueryRewriter:
    return REWRITERS.build(settings.query_rewrite, settings)


class IdentityRewriter:
    name = "off"

    def rewrite(self, question: str) -> list[str]:
        return [question]


class HeuristicRewriter:
    """Original question, its content words, and clauses split on and/or."""

    name = "heuristic"

    def rewrite(self, question: str) -> list[str]:
        variants = [question]
        keywords = " ".join(content_tokens(question))
        if len(keywords.split()) >= 2:
            variants.append(keywords)
        for clause in _CLAUSE.split(question):
            cleaned = clause.strip(" ?.")
            if len(content_tokens(cleaned)) >= 2:
                variants.append(cleaned)
        return _unique(variants)


class GeminiRewriter:
    name = "gemini"

    def __init__(self, settings: Settings) -> None:
        from openai import OpenAI

        if not settings.gemini_api_key:
            raise ValueError("QUERY_REWRITE=gemini requires GEMINI_API_KEY")
        self._prompt = load_prompt(settings.rewrite_prompt)
        self._model = settings.chat_model
        self._client = OpenAI(
            api_key=settings.gemini_api_key,
            base_url=settings.gemini_base_url,
        )

    def rewrite(self, question: str) -> list[str]:
        response = self._client.chat.completions.create(
            model=self._model,
            temperature=0,
            messages=[
                {"role": "system", "content": self._prompt.system},
                {"role": "user", "content": self._prompt.render_user(question=question)},
            ],
        )
        raw = response.choices[0].message.content or ""
        return _unique([question, *json_strings(raw, "queries")])


def _unique(items: list[str]) -> list[str]:
    seen: list[str] = []
    for item in items:
        cleaned = " ".join(item.split())
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return seen


def _identity(settings: Settings) -> QueryRewriter:
    return IdentityRewriter()


def _heuristic(settings: Settings) -> QueryRewriter:
    return HeuristicRewriter()


def _gemini(settings: Settings) -> QueryRewriter:
    return GeminiRewriter(settings)


for _name, _builder in (
    ("off", _identity),
    ("heuristic", _heuristic),
    ("gemini", _gemini),
):
    register_rewriter(_name, _builder)
