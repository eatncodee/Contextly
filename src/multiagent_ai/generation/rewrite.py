"""Query rewrite before the ANN probe.

The original question is always kept. Variants are extra probes. Reranking
still uses the question the user asked.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Protocol

from multiagent_ai.config import Settings
from multiagent_ai.ingestion.strategies import _json_strings
from multiagent_ai.textutil import content_tokens

_CLAUSE = re.compile(r"\s+(?:and|or)\s+|;\s*", re.IGNORECASE)


class QueryRewriter(Protocol):
    name: str

    def rewrite(self, question: str) -> list[str]:
        """Return search strings. The first entry is the original question."""


def register_rewriter(name: str, builder: Callable[[Settings], QueryRewriter]) -> None:
    key = name.strip().lower()
    if not key:
        raise ValueError("rewriter name must not be empty")
    _BUILDERS[key] = builder


def build_rewriter(settings: Settings) -> QueryRewriter:
    key = settings.query_rewrite.strip().lower()
    builder = _BUILDERS.get(key)
    if builder is None:
        known = ", ".join(sorted(_BUILDERS))
        raise ValueError(f"unknown query rewrite '{settings.query_rewrite}'. Known: {known}")
    return builder(settings)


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
                {
                    "role": "system",
                    "content": (
                        "Write three short search queries for a document index. "
                        "Reply with a JSON object {\"queries\": [\"...\"]}. "
                        "Do not answer the question."
                    ),
                },
                {"role": "user", "content": question},
            ],
        )
        raw = response.choices[0].message.content or ""
        return _unique([question, *_json_strings(raw, "queries")])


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


_BUILDERS: dict[str, Callable[[Settings], QueryRewriter]] = {}
for _name, _builder in (
    ("off", _identity),
    ("heuristic", _heuristic),
    ("gemini", _gemini),
):
    register_rewriter(_name, _builder)
