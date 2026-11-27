"""The passthrough baseline keeps retriever order; the registry builds both rerankers."""

from contextly.config import Settings
from contextly.domain import RetrievedChunk
from contextly.generation.reranker import PassthroughReranker, build_reranker


def _hit(chunk_id: str, score: float) -> RetrievedChunk:
    return RetrievedChunk(id=chunk_id, text=chunk_id, metadata={}, score=score)


def test_passthrough_keeps_score_order_and_top_k():
    ranked = PassthroughReranker().rerank("q", [_hit("a", 0.2), _hit("b", 0.9), _hit("c", 0.5)], top_k=2)
    assert [hit.id for hit in ranked] == ["b", "c"]
    assert ranked[0].rerank_score == 0.9


def test_registry_builds_named_rerankers():
    assert build_reranker(Settings(reranker="none")).name == "none"
    assert build_reranker(Settings(reranker="hybrid")).name == "hybrid"
