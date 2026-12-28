"""Time Contextly locally in a fresh Chroma directory. Run from the repository root on Linux."""

from __future__ import annotations

import argparse
import json
import math
import platform
import random
import resource
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from contextly.app import ProductionRAG
from contextly.config import Settings
from contextly.domain import Chunk
from contextly.evaluation.golden import GoldenItem, dataset_fingerprint, load_golden
from contextly.indexing.base import open_store
from contextly.indexing.embeddings import build_embedder
from contextly.indexing.filters import MetadataFilter
from contextly.retrieval.base import Retriever, build_retriever

CORPUS = Path("evals/k8s/corpus")
GOLDEN = CORPUS.parent / "golden.jsonl"
WARMUP = 5
BATCH = 500
WORDS = 40


def peak_mib() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def percentiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {f"p{p}": ordered[math.ceil(p * len(values) / 100) - 1] for p in (50, 95, 99)}


def measure(run: Callable[[GoldenItem], dict[str, float]], questions: list[GoldenItem], clients: int) -> dict:
    """Closed loop. Each worker starts its next request on completion. Exceptions abort the run."""

    def timed(item: GoldenItem) -> dict[str, float]:
        started = perf_counter()
        stages = run(item)
        return {"elapsed": round((perf_counter() - started) * 1000, 3), **stages}

    with ThreadPoolExecutor(max_workers=clients) as pool:
        list(pool.map(timed, questions[:WARMUP]))
        start = perf_counter()
        samples = list(pool.map(timed, questions))
        duration = perf_counter() - start
    series = {stage: [s[stage] for s in samples] for stage in samples[0]}
    return {
        "clients": clients,
        "queries": len(samples),
        "seconds": round(duration, 6),
        "queries_per_second": round(len(samples) / duration, 3),
        "latency_ms": {stage: percentiles(times) for stage, times in series.items()},
        "peak_rss_mib": peak_mib(),
        "samples_ms": series,
    }


def production(settings: Settings, questions: list[GoldenItem], cache: Path | None) -> dict:
    settings = replace(settings.with_profile(Path("profiles/production.toml")), embedding_cache_path=cache)
    app = ProductionRAG(settings)
    report = app.ingest(CORPUS)
    if report.failed or report.superseded or not report.sources or app.store.count() != report.chunks_written:
        raise RuntimeError("Incomplete Kubernetes index")

    def query(item: GoldenItem) -> dict[str, float]:
        result = app.query(item.question, filters=MetadataFilter(**item.filters))
        if not result.chunks or not result.answer:
            raise RuntimeError(f"Empty query result for {item.id}")
        return {key: result.timings_ms[key] for key in ("retrieve", "rerank", "generate")}

    return {
        "profile": app.describe(),
        "documents": len(report.sources),
        "chunks": report.chunks_written,
        "cached_document_embeddings": cache is not None,
        "candidate_k": settings.candidate_k,
        "top_k": settings.top_k,
        "run": measure(query, questions, 1),
    }


def document(number: int, words: list[str], offset: int) -> Chunk:
    source = f"sample-{number}.txt"
    text = f"Record {number} " + " ".join(words[offset : offset + WORDS])
    return Chunk(source, text, text, {"source": source, "chunk_index": 0, "file_type": "txt"})


def search(retriever: Retriever, k: int, questions: list[GoldenItem], clients: int) -> dict:
    def run(item: GoldenItem) -> dict[str, float]:
        hits = retriever.retrieve(item.question, MetadataFilter(), k)
        if len(hits) != k or len({hit.id for hit in hits}) != k:
            raise RuntimeError(f"Incomplete candidate list for {item.id}")
        return {}

    return {"retriever": retriever.name, **measure(run, questions, clients)}


def scale(settings: Settings, questions: list[GoldenItem], sizes: list[int], out: Path, report: dict) -> None:
    """Grow one index. Count only document construction, embedding and upsert in the build timer."""
    settings = replace(settings, embedding_provider="local-hash", candidate_k=40)
    embedder = build_embedder(settings)
    store = open_store(settings, embedder)
    words = [word for p in sorted(CORPUS.rglob("*.md")) for word in p.read_text(encoding="utf-8").split()]
    offsets = random.Random(42).sample(range(len(words) - WORDS + 1), max(sizes))
    report.update(
        embedder=embedder.name,
        dimensions=embedder.dim,
        batch=BATCH,
        candidate_k=settings.candidate_k,
        window_words=WORDS,
        sizes=sizes,
        checkpoints=[],
    )
    build_seconds = 0.0
    for size in sizes:
        start = store.count()
        started = perf_counter()
        for first in range(start, size, BATCH):
            batch = [document(i, words, offsets[i]) for i in range(first, min(first + BATCH, size))]
            store.upsert(batch, embedder.embed_documents([c.text for c in batch]))
        build_seconds += perf_counter() - started
        if store.count() != size or len({hit.id for hit in store.scan()}) != size:
            raise RuntimeError(f"Expected {size} indexed documents")
        runs = []
        for name in ("dense", "hybrid"):
            retriever = build_retriever(replace(settings, retriever=name), store)
            for clients in (1, 4):
                result = search(retriever, settings.candidate_k, questions, clients)
                runs.append(result)
                print(size, name, clients, result["latency_ms"], flush=True)
            retriever.invalidate()
        report["checkpoints"].append(
            {
                "documents": size,
                "build_seconds": round(build_seconds, 6),
                "documents_per_second": round(size / build_seconds, 2),
                "peak_rss_mib": peak_mib(),
                "runs": runs,
            }
        )
        # Retain completed sizes if a larger index hits a resource limit.
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--document-cache", type=Path, help="Optional cache for Kubernetes ingestion only")
    parser.add_argument(
        "--scale", type=int, nargs="+", help="Instead measure synthetic index sizes in ascending order"
    )
    args = parser.parse_args()
    if args.scale and (args.document_cache or min(args.scale) < 40 or args.scale != sorted(set(args.scale))):
        parser.error("--scale needs increasing sizes of at least 40 and no document cache")
    questions = load_golden(GOLDEN)
    with TemporaryDirectory(prefix="contextly-latency-", dir=".") as root:
        settings = Settings(chroma_path=Path(root) / "index", vector_store="chroma")
        report = {
            "python": platform.python_version(),
            "chroma": version("chromadb"),
            "questions": dataset_fingerprint(GOLDEN),
            "warmup": WARMUP,
        }
        if args.scale:
            scale(settings, questions, args.scale, args.out, report)
        else:
            report.update(production(settings, questions, args.document_cache))
            args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
