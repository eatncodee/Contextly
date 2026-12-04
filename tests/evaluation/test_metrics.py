"""Evidence-based relevance and the deterministic metric definitions."""

import math

from contextly.domain import RetrievedChunk
from contextly.evaluation.golden import Evidence
from contextly.evaluation.metrics import (
    citation_scores,
    covers,
    lexical_faithfulness,
    percentile,
    retrieval_scores,
    strip_citations,
    token_f1,
)

QUOTE = "A ReplicaSet ensures that a specified number of pod replicas are running at any given time."
EVIDENCE = Evidence("rs.md", QUOTE)


def _chunk(chunk_id: str, text: str, source: str = "rs.md") -> RetrievedChunk:
    return RetrievedChunk(id=chunk_id, text=text, metadata={"source": source}, score=0.5)


def test_a_chunk_covers_evidence_only_from_the_same_source():
    assert covers(_chunk("a", f"[RS]\nIntro. {QUOTE} More."), EVIDENCE)
    assert not covers(_chunk("b", QUOTE, source="other.md"), EVIDENCE)


def test_a_quote_split_across_chunks_credits_the_larger_half():
    words = QUOTE.split()
    first, second = " ".join(words[:10]), " ".join(words[8:])
    assert covers(_chunk("a", first), EVIDENCE) or covers(_chunk("b", second), EVIDENCE)


def test_retrieval_scores_rank_aware():
    chunks = [_chunk("x", "unrelated text about volumes"), _chunk("a", QUOTE)]
    scores = retrieval_scores(chunks, [EVIDENCE])
    assert scores["hit"] == 1.0
    assert scores["recall"] == 1.0
    assert scores["precision"] == 0.5
    assert scores["mrr"] == 0.5
    assert math.isclose(scores["ndcg"], 1 / math.log2(3))


def test_retrieval_scores_zero_when_evidence_missing():
    scores = retrieval_scores([_chunk("x", "nothing relevant here at all")], [EVIDENCE])
    assert scores == {"hit": 0.0, "recall": 0.0, "precision": 0.0, "mrr": 0.0, "ndcg": 0.0}


def test_citation_scores_separate_validity_and_support():
    good, off_topic = _chunk("a", QUOTE), _chunk("x", "volumes and storage classes")
    scores = citation_scores([good, off_topic], {"a", "x"}, [EVIDENCE])
    assert scores == {"citation_validity": 1.0, "citation_support": 0.5, "citation_recall": 1.0}


def test_token_f1_ignores_citations_and_stopwords():
    answer = strip_citations("Pods stay running at the replica count [rs.md | RS | 0].")
    assert "[" not in answer
    assert token_f1("specified number of pod replicas running", QUOTE) > 0.5
    assert token_f1("completely different words", QUOTE) == 0.0


def test_lexical_faithfulness_flags_unsupported_sentences():
    contexts = [QUOTE]
    assert lexical_faithfulness("A ReplicaSet keeps a specified number of pod replicas running.", contexts) == 1.0
    assert lexical_faithfulness("Kubernetes was written by penguins in 1802.", contexts) == 0.0


def test_percentile_nearest_rank():
    assert percentile([10, 20, 30, 40], 50) == 20
    assert percentile([10, 20, 30, 40], 95) == 40
    assert percentile([], 50) == 0.0


def test_sibling_sentence_with_shared_vocabulary_is_not_relevant():
    ingress = Evidence("np.md", "An ingress rule allows traffic from pods in namespaces matching the selector.")
    egress_chunk = _chunk(
        "e", "An egress rule allows traffic to workloads in namespaces matching selectors.", "np.md"
    )
    assert not covers(egress_chunk, ingress)


def test_a_different_feature_state_line_on_the_same_page_is_not_relevant():
    version = Evidence("p.md", "*Feature state: Kubernetes v1.21 [stable]*")
    other = _chunk("o", "## Other feature\n\n*Feature state: Kubernetes v1.25 [stable]*", "p.md")
    same = _chunk("s", "## Immutable\n\n*Feature state: Kubernetes v1.21 [stable]*", "p.md")
    assert not covers(other, version)
    assert covers(same, version)


def test_alternative_evidence_on_another_page_counts():
    evidence = Evidence("a.md", QUOTE, alternatives=(Evidence("b.md", QUOTE),))
    assert covers(_chunk("b", QUOTE, source="b.md"), evidence)


def test_ndcg_with_half_the_evidence_is_below_one():
    second = Evidence("rs.md", "Deployments manage ReplicaSets and provide declarative updates to Pods along with features.")
    scores = retrieval_scores([_chunk("a", QUOTE), _chunk("x", QUOTE)], [EVIDENCE, second])
    assert scores["recall"] == 0.5
    ideal = 1 + 1 / math.log2(3)
    assert math.isclose(scores["ndcg"], 1 / ideal)


def test_ndcg_reaches_one_when_every_evidence_item_is_found():
    second = Evidence("rs.md", "Deployments manage ReplicaSets and provide declarative updates to Pods along with features.")
    chunks = [_chunk("a", QUOTE), _chunk("d", second.quote)]
    scores = retrieval_scores(chunks, [EVIDENCE, second])
    assert scores["recall"] == 1.0
    assert math.isclose(scores["ndcg"], 1.0)


def test_ndcg_never_exceeds_one_when_one_chunk_covers_two_items():
    second = Evidence("rs.md", "Deployments manage ReplicaSets and provide declarative updates to Pods along with features.")
    both = _chunk("a", f"{QUOTE} {second.quote}")
    scores = retrieval_scores([both], [EVIDENCE, second])
    assert scores["recall"] == 1.0
    assert scores["ndcg"] == 1.0


def test_a_split_nine_word_quote_credits_the_chunk_with_half_of_it():
    words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta", "iota"]
    evidence = Evidence("s.md", " ".join(words))
    half = _chunk("h", " ".join(words[:5]), source="s.md")
    short = _chunk("s", " ".join(words[:4]), source="s.md")
    assert covers(half, evidence)
    assert not covers(short, evidence)


def test_returning_fewer_chunks_than_k_does_not_raise_ndcg_or_precision():
    second = Evidence("rs.md", "Deployments manage ReplicaSets and provide declarative updates to Pods along with features.")
    filler = [_chunk(f"x{i}", "nothing relevant here at all") for i in range(4)]
    full = retrieval_scores([_chunk("a", QUOTE), *filler], [EVIDENCE, second], k=5)
    truncated = retrieval_scores([_chunk("a", QUOTE)], [EVIDENCE, second], k=5)
    assert truncated["ndcg"] == full["ndcg"] < 1.0
    assert truncated["precision"] == full["precision"] == 0.2
