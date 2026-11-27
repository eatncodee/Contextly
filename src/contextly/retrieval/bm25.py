"""Okapi BM25 over an in-memory token list. Pure functions, no I/O."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

from contextly.text import tokenize


@dataclass
class BM25Index:
    """Postings for one fixed document set. Build once, score many queries."""

    documents: list[list[str]]
    k1: float = 1.5
    b: float = 0.75
    _frequencies: list[Counter[str]] = field(init=False, repr=False)
    _document_frequency: Counter[str] = field(init=False, repr=False)
    _avg_len: float = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._frequencies = [Counter(tokens) for tokens in self.documents]
        self._document_frequency = Counter()
        for tokens in self.documents:
            self._document_frequency.update(set(tokens))
        total = sum(len(tokens) for tokens in self.documents)
        self._avg_len = (total / len(self.documents)) if self.documents else 1.0
        self._avg_len = self._avg_len or 1.0

    @classmethod
    def from_texts(cls, texts: list[str], k1: float = 1.5, b: float = 0.75) -> BM25Index:
        return cls([tokenize(text) for text in texts], k1=k1, b=b)

    def scores(self, query: str) -> list[float]:
        terms = tokenize(query)
        count = len(self.documents)
        if count == 0 or not terms:
            return [0.0] * count
        out: list[float] = []
        for tokens, frequencies in zip(self.documents, self._frequencies, strict=True):
            length = len(tokens) or 1
            score = 0.0
            for term in terms:
                freq = frequencies.get(term, 0)
                if not freq:
                    continue
                df = self._document_frequency[term]
                idf = math.log(1 + (count - df + 0.5) / (df + 0.5))
                denom = freq + self.k1 * (1 - self.b + self.b * length / self._avg_len)
                score += idf * (freq * (self.k1 + 1)) / denom
            out.append(score)
        return out
