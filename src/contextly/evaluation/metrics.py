"""Deterministic retrieval and answer metrics. Pure functions, no model calls.

Relevance is judged against verbatim evidence, not chunk ids. A chunk is
relevant to an evidence quote when it comes from the same source (or from
one of the quote's listed alternatives) and contains an unbroken, in-order
run of the quote's words at least `required_run(n)` long, where n is the
quote's length in words: the whole quote when n <= 8, otherwise half the
quote rounded up. Short quotes such as a feature-state line must therefore
match exactly, a sibling sentence that merely shares vocabulary does not
count, and a quote split across two chunks credits whichever chunk holds a
long enough piece.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence

from contextly.domain import RetrievedChunk
from contextly.evaluation.golden import Evidence
from contextly.text import content_tokens, sentences, tokenize

_CITATION = re.compile(r"\s*\[[^\[\]]*\|[^\[\]]*\|[^\[\]]*\]")


def required_run(words: int) -> int:
    return words if words <= 8 else math.ceil(0.5 * words)


def longest_run(quote_tokens: Sequence[str], chunk_tokens: Sequence[str]) -> int:
    """Length of the longest contiguous run of `quote_tokens` that appears contiguously in `chunk_tokens`."""
    if not quote_tokens or not chunk_tokens:
        return 0
    best = 0
    previous = [0] * (len(chunk_tokens) + 1)
    for q in quote_tokens:
        current = [0] * (len(chunk_tokens) + 1)
        for j, c in enumerate(chunk_tokens, start=1):
            if q == c:
                current[j] = previous[j - 1] + 1
                if current[j] > best:
                    best = current[j]
        previous = current
    return best


def evidence_coverage(chunk_text: str, quote: str) -> float:
    """Longest contiguous run of the quote in the chunk, as a share of the quote."""
    wanted = tokenize(quote)
    if not wanted:
        return 0.0
    return longest_run(wanted, tokenize(chunk_text)) / len(wanted)


def _matches(chunk: RetrievedChunk, evidence: Evidence) -> bool:
    if str(chunk.metadata.get("source", "")) != evidence.source:
        return False
    wanted = tokenize(evidence.quote)
    return bool(wanted) and longest_run(wanted, tokenize(chunk.text)) >= required_run(len(wanted))


def covers(chunk: RetrievedChunk, evidence: Evidence) -> bool:
    return any(_matches(chunk, option) for option in (evidence, *evidence.alternatives))


def relevance_matrix(chunks: Sequence[RetrievedChunk], evidence: Sequence[Evidence]) -> list[list[bool]]:
    """`matrix[i][j]` is True when chunk i covers evidence j."""
    return [[covers(chunk, item) for item in evidence] for chunk in chunks]


def retrieval_scores(
    chunks: Sequence[RetrievedChunk], evidence: Sequence[Evidence], k: int | None = None
) -> dict[str, float]:
    """hit, recall, precision, MRR, and nDCG at the nominal cutoff `k` (default: len(chunks)).

    Pass the configured top_k: a pipeline that returns fewer chunks must not
    shrink the ideal DCG or the precision denominator and so score higher.

    nDCG credits each evidence item once, at the first rank that covers it,
    against an ideal where each of the top min(k, len(evidence)) ranks holds
    one evidence item. The score is clamped at 1 so a single chunk covering
    several evidence items cannot exceed a perfect ranking.
    """
    if not evidence:
        return {}
    matrix = relevance_matrix(chunks, evidence)
    relevant = [any(row) for row in matrix]
    first_rank = [
        next((i + 1 for i in range(len(chunks)) if matrix[i][j]), 0) for j in range(len(evidence))
    ]
    found = [rank > 0 for rank in first_rank]
    first = next((rank for rank, flag in enumerate(relevant, start=1) if flag), 0)
    dcg = sum(1.0 / math.log2(rank + 1) for rank in first_rank if rank)
    cutoff = max(k or 0, len(chunks))
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, min(cutoff, len(evidence)) + 1))
    return {
        "hit": 1.0 if any(found) else 0.0,
        "recall": sum(found) / len(evidence),
        "precision": (sum(relevant) / cutoff) if cutoff else 0.0,
        "mrr": (1.0 / first) if first else 0.0,
        "ndcg": min(dcg / ideal, 1.0) if ideal else 0.0,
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
