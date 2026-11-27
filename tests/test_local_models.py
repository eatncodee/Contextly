"""Local ONNX models: run only when the `local` extra is installed."""

import pytest

from contextly.config import Settings
from contextly.domain import RetrievedChunk

pytest.importorskip("fastembed")
pytestmark = pytest.mark.slow


def test_fastembed_embedder_records_its_model_and_ranks_semantically():
    from contextly.indexing.embeddings import build_embedder
    from contextly.text import cosine

    embedder = build_embedder(Settings(embedding_provider="fastembed"))
    assert embedder.name == "fastembed/BAAI/bge-small-en-v1.5"
    assert embedder.dim == 384
    query = embedder.embed_query("How do I keep a fixed number of pods running?")
    near, far = embedder.embed_documents(
        ["A ReplicaSet maintains a stable set of replica Pods.", "Refunds are issued within 30 days."]
    )
    assert cosine(query, near) > cosine(query, far)


def test_cross_encoder_puts_the_relevant_passage_first():
    from contextly.generation.reranker import build_reranker

    reranker = build_reranker(Settings(reranker="cross-encoder"))
    hits = [
        RetrievedChunk("refund", "Refunds are issued within 30 days of purchase.", {}, 0.9),
        RetrievedChunk("pod", "A Pod is the smallest deployable unit of computing in Kubernetes.", {}, 0.2),
    ]
    ranked = reranker.rerank("what is a pod", hits, top_k=2)
    assert ranked[0].id == "pod"
    assert "cross_encoder" in ranked[0].signals
