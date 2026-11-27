"""Deterministic retrieval and answer metrics. Pure functions, no model calls.

Relevance is judged against verbatim evidence, not chunk ids: a chunk is
relevant to an evidence quote when it comes from the same source and holds
at least `COVERAGE` of the quote's word 3-grams. A quote split across two
chunks therefore credits each half, and every chunker is scored the same way.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence

from contextly.domain import RetrievedChunk
from contextly.evaluation.golden import Evidence
from contextly.text import content_tokens, sentences, tokenize

COVERAGE = 0.5
_CITATION = re.compile(r"\s*\[[^\[\]]*\|[^\[\]]*\|[^\[\]]*\]")


def shingles(text: str, n: int = 3) -> set[tuple[str, ...]]:
    tokens = tokenize(text)
    if len(tokens) < n:
        return {tuple(tokens)} if tokens else set()
    return {tuple(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def evidence_coverage(chunk_text: str, quote: str) -> float:
    wanted = shingles(quote)
    if not wanted:
        return 0.0
    return len(wanted & shingles(chunk_text)) / len(wanted)


def covers(chunk: RetrievedChunk, evidence: Evidence) -> bool:
    if str(chunk.metadata.get("source", "")) != evidence.source:
        return False
    return evidence_coverage(chunk.text, evidence.quote) >= COVERAGE


def relevance_matrix(chunks: Sequence[RetrievedChunk], evidence: Sequence[Evidence]) -> list[list[bool]]:
    """`matrix[i][j]` is True when chunk i covers evidence j."""
    return [[covers(chunk, item) for item in evidence] for chunk in chunks]


def retrieval_scores(chunks: Sequence[RetrievedChunk], evidence: Sequence[Evidence]) -> dict[str, float]:
    """hit, recall, precision, MRR, and nDCG at k = len(chunks), with binary relevance."""
    if not evidence:
        return {}
    matrix = relevance_matrix(chunks, evidence)
    relevant = [any(row) for row in matrix]
    found = [any(matrix[i][j] for i in range(len(chunks))) for j in range(len(evidence))]
    first = next((rank for rank, flag in enumerate(relevant, start=1) if flag), 0)
    dcg = sum(1.0 / math.log2(rank + 1) for rank, flag in enumerate(relevant, start=1) if flag)
    ideal_hits = min(len(chunks), len(evidence)) or 1
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return {
        "hit": 1.0 if any(found) else 0.0,
        "recall": sum(found) / len(evidence),
        "precision": (sum(relevant) / len(chunks)) if chunks else 0.0,
        "mrr": (1.0 / first) if first else 0.0,
        "ndcg": min(1.0, dcg / idcg),
    }


def citation_scores(
    cited: Sequence[RetrievedChunk], retrieved_ids: set[str], evidence: Sequence[Evidence]
) -> dict[str, float]:
    """Validity: cited chunks were retrieved. Support: they cover gold evidence. Recall: evidence cited."""
    if not cited:
        return {"citation_validity": 0.0, "citation_support": 0.0, "citation_recall": 0.0}
    matrix = relevance_matrix(cited, evidence)
    return {
        "citation_validity": sum(chunk.id in retrieved_ids for chunk in cited) / len(cited),
        "citation_support": sum(any(row) for row in matrix) / len(cited),
        "citation_recall": (
            sum(any(matrix[i][j] for i in range(len(cited))) for j in range(len(evidence))) / len(evidence)
            if evidence
            else 0.0
        ),
    }


def strip_citations(answer: str) -> str:
    return _CITATION.sub("", answer).strip()


def token_f1(prediction: str, gold: str) -> float:
    """SQuAD-style token F1 over content words."""
    predicted = Counter(content_tokens(prediction))
    expected = Counter(content_tokens(gold))
    common = sum((predicted & expected).values())
    if not common:
        return 0.0
    precision = common / sum(predicted.values())
    recall = common / sum(expected.values())
    return 2 * precision * recall / (precision + recall)


def lexical_faithfulness(answer: str, contexts: Sequence[str], threshold: float = 0.6) -> float:
    """Share of answer sentences whose content words mostly appear in one context.

    Independent of the pipeline's embedder so every profile is scored on the
    same scale.
    """
    claims = [sentence for sentence in sentences(strip_citations(answer)) if content_tokens(sentence)]
    if not claims:
        return 0.0
    context_terms = [set(content_tokens(context)) for context in contexts]
    supported = 0
    for claim in claims:
        terms = set(content_tokens(claim))
        best = max((len(terms & ctx) / len(terms) for ctx in context_terms), default=0.0)
        if best >= threshold:
            supported += 1
    return supported / len(claims)


def percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(pct / 100 * len(ordered)) - 1))
    return ordered[index]
