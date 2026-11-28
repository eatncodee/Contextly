"""Pure text helpers shared by chunking, retrieval, and evaluation.

Nothing in this module reads a file, calls a model, or touches the index.
"""

from __future__ import annotations

import hashlib
import json
import re

_TOKEN = re.compile(r"[a-z0-9]+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "of",
        "to",
        "in",
        "on",
        "for",
        "and",
        "or",
        "is",
        "are",
        "was",
        "were",
        "be",
        "how",
        "what",
        "when",
        "where",
        "who",
        "why",
        "do",
        "does",
        "did",
        "have",
        "has",
        "had",
        "i",
        "you",
        "we",
        "they",
        "it",
        "this",
        "that",
        "with",
        "from",
        "by",
        "at",
        "as",
        "up",
        "can",
        "many",
        "much",
    }
)


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def content_tokens(text: str) -> list[str]:
    """Word tokens with stopwords removed, for overlap that should mean something."""
    return [token for token in tokenize(text) if token not in _STOPWORDS and len(token) > 1]


def query_coverage(query: str, text: str) -> float:
    """Share of the query's content words that also appear in `text`."""
    query_terms = set(content_tokens(query))
    if not query_terms:
        return 0.0
    text_terms = set(content_tokens(text))
    return len(query_terms & text_terms) / len(query_terms)


def sentences(text: str) -> list[str]:
    parts = [part.strip() for part in _SENTENCE.split(text.strip())]
    return [part for part in parts if part]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def token_overlap(left: str, right: str) -> float:
    """Jaccard overlap of word tokens. Empty inputs score 0."""
    a = set(tokenize(left))
    b = set(tokenize(right))
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def json_strings(raw: str, key: str) -> list[str]:
    """Read a string list from the first JSON object in a model reply."""
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end <= start:
        return []
    try:
        payload = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return []
    values = payload.get(key, [])
    if not isinstance(values, list):
        return []
    return [item.strip() for item in values if isinstance(item, str) and item.strip()]


def cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right) or not left:
        return 0.0
    dot = 0.0
    norm_l = 0.0
    norm_r = 0.0
    for a, b in zip(left, right, strict=True):
        dot += a * b
        norm_l += a * a
        norm_r += b * b
    if norm_l == 0.0 or norm_r == 0.0:
        return 0.0
    return dot / ((norm_l ** 0.5) * (norm_r ** 0.5))
