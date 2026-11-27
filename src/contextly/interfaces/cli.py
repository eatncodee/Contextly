"""Command line for ingest, query, eval, stats, and serve."""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

from contextly.app import ProductionRAG
from contextly.compare import evaluate_chunker, record_chunker_result
from contextly.config import load_settings
from contextly.indexing.filters import MetadataFilter, parse_filter_expression


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="contextly")
    parser.add_argument("--profile", type=Path, help="Pipeline profile TOML. Overrides the environment.")
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="Chunk a file or directory and write the ANN index")
    ingest.add_argument("path", type=Path)
    ingest.add_argument("--chunker", help="fixed, fixed-overlap, section, recursive, semantic, parent-child, agentic")

    query = sub.add_parser("query", help="Filter, search, rerank, and answer")
    query.add_argument("question")
    query.add_argument("--filter", default="", help="source:file.md file_type:md")
    query.add_argument("--source")
    query.add_argument("--section")
    query.add_argument("--file-type")
    query.add_argument("--top-k", type=int)
    query.add_argument("--rewrite", choices=("off", "heuristic", "gemini"))

    evaluate = sub.add_parser("eval", help="Run questions from a JSON dataset and score them")
    evaluate.add_argument("dataset", type=Path)
    evaluate.add_argument("--evaluator", choices=("heuristic", "ragas"), default="heuristic")

    compare = sub.add_parser(
        "compare",
        help="Score the active chunker and update the results ledger",
    )
    compare.add_argument("path", type=Path)
    compare.add_argument("dataset", type=Path)
    compare.add_argument(
        "--chunker",
        help="Overrides CHUNKER for this run. One strategy.",
    )
    compare.add_argument(
        "--record",
        type=Path,
        help="Ledger file. Defaults to chunker_results.json beside the dataset.",
    )
    compare.add_argument("--evaluator", choices=("heuristic", "ragas"), default="heuristic")

    bench = sub.add_parser("bench", help="Score profiles on the golden set in a TTL sandbox and update the ledger")
    bench.add_argument("profiles", nargs="*", type=Path, help="Profile TOML files. Empty runs the current settings.")
    bench.add_argument("--corpus", type=Path, default=Path("evals/k8s/corpus"))
    bench.add_argument("--golden", type=Path, default=Path("evals/k8s/golden.jsonl"))
    bench.add_argument("--ledger", type=Path, default=Path("results/ledger.json"))
    bench.add_argument("--limit", type=int, help="Score only the first N golden items")
    bench.add_argument("--ttl", type=float, default=3600, help="Sandbox time-to-live in seconds")
    bench.add_argument("--no-record", action="store_true", help="Print results without writing the ledger")

    golden = sub.add_parser("golden-check", help="Validate that every gold quote exists in its source file")
    golden.add_argument("--corpus", type=Path, default=Path("evals/k8s/corpus"))
    golden.add_argument("--golden", type=Path, default=Path("evals/k8s/golden.jsonl"))

    sub.add_parser("stats", help="Show index size and ANN settings")
    sub.add_parser("components", help="List every registered implementation for each stage")
    sub.add_parser("reset", help="Delete the active vector collection")

    serve = sub.add_parser("serve", help="Run the HTTP API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    args = parser.parse_args(argv)
    if args.command == "components":
        print(json.dumps(_components(), indent=2))
        return
    if args.command == "golden-check":
        _golden_check(args.golden, args.corpus)
        return
    if args.profile and not args.profile.exists():
        parser.error(f"profile not found: {args.profile}")
    settings = load_settings(args.profile)
    if args.command == "bench":
        _bench(parser, args, settings)
        return
    if args.command == "ingest" and args.chunker:
        settings = replace(settings, chunker=args.chunker.strip().lower())
    if args.command == "query" and args.rewrite:
        settings = replace(settings, query_rewrite=args.rewrite)

    if args.command == "compare":
        if not args.path.exists():
            parser.error(f"path not found: {args.path}")
        if not args.dataset.exists():
            parser.error(f"dataset not found: {args.dataset}")
        samples = json.loads(args.dataset.read_text(encoding="utf-8"))
        chunker = (args.chunker or settings.chunker).strip().lower()
        row = evaluate_chunker(args.path, samples, settings, chunker, evaluator=args.evaluator)
        record_path = args.record or args.dataset.parent / "chunker_results.json"
        ledger = record_chunker_result(record_path, row)
        print(json.dumps({"recorded": str(record_path), "results": ledger}, indent=2))
        return

    rag = ProductionRAG(settings)

    if args.command == "ingest":
        if not args.path.exists():
            parser.error(f"path not found: {args.path}")
        report = rag.ingest(args.path)
        print(
            json.dumps(
                {
                    "sources": report.sources,
                    "chunks_written": report.chunks_written,
                    "embedding_provider": report.embedding_provider,
                    "chunker": report.chunker,
                },
                indent=2,
            )
        )
        return

    if args.command == "query":
        filters = parse_filter_expression(args.filter) if args.filter else MetadataFilter()
        if args.source or args.section or args.file_type:
            filters = MetadataFilter(
                source=args.source or filters.source,
                file_type=args.file_type or filters.file_type,
                section=args.section or filters.section,
                section_level_max=filters.section_level_max,
                page_min=filters.page_min,
                page_max=filters.page_max,
            )
        result = rag.query(args.question, filters=filters, top_k=args.top_k)
        print(
            json.dumps(
                {
                    "answer": result.answer,
                    "generator": result.generator,
                    "pipeline": result.pipeline,
                    "rewrites": result.rewrites,
                    "filters": result.filters,
                    "citations": [citation.as_dict() for citation in result.citations],
                    "chunks": [
                        {
                            "id": chunk.id,
                            "score": chunk.score,
                            "rerank_score": chunk.rerank_score,
                            "metadata": chunk.metadata,
                            "text": chunk.text,
                        }
                        for chunk in result.chunks
                    ],
                },
                indent=2,
            )
        )
        return

    if args.command == "eval":
        rows = json.loads(args.dataset.read_text(encoding="utf-8"))
        reports = []
        for row in rows:
            filters = MetadataFilter(
                source=row.get("source"),
                section=row.get("section_filter"),
                file_type=row.get("file_type"),
            )
            result = rag.query(row["question"], filters=filters)
            scores = rag.evaluate_result(
                result,
                ground_truth=row.get("ground_truth"),
                relevant_section=row.get("relevant_section"),
                relevant_chunk_ids=row.get("relevant_chunk_ids"),
                evaluator=args.evaluator,
            )
            reports.append(
                {
                    "question": row["question"],
                    "answer": result.answer,
                    "citations": [citation.as_dict() for citation in result.citations],
                    "faithfulness": scores.faithfulness,
                    "answer_relevance": scores.answer_relevance,
                    "context_precision": scores.context_precision,
                    "context_recall": scores.context_recall,
                    "retrieval_hit_rate": scores.retrieval_hit_rate,
                    "composite": scores.composite,
                }
            )
        print(json.dumps(reports, indent=2))
        return

    if args.command == "reset":
        path = rag.reset()
        print(json.dumps({"removed": str(path), "exists": path.exists()}))
        return

    if args.command == "stats":
        print(
            json.dumps(
                {
                    "count": rag.store.count(),
                    "embedding_provider": rag.embedder.name,
                    "vector_store": rag.settings.resolved_vector_store(),
                    "chunker": rag.settings.chunker,
                    "pipeline": rag.describe(),
                    "index": rag.store.index_metadata(),
                },
                indent=2,
            )
        )
        return

    if args.command == "serve":
        import uvicorn

        from contextly.interfaces.api import create_app

        uvicorn.run(create_app(rag=rag), host=args.host, port=args.port)


def _golden_check(golden: Path, corpus: Path) -> None:
    from contextly.evaluation.golden import load_golden, validate

    items = load_golden(golden)
    problems = validate(items, corpus)
    answerable = sum(item.answerable for item in items)
    print(json.dumps({"items": len(items), "answerable": answerable, "unanswerable": len(items) - answerable,
                      "problems": problems}, indent=2))
    if problems:
        raise SystemExit(1)


def _bench(parser: argparse.ArgumentParser, args: argparse.Namespace, settings) -> None:
    import sys

    from contextly.bench import record_runs, render_markdown, run_benchmark, run_details
    from contextly.evaluation.golden import dataset_fingerprint, load_golden, validate

    for path in (args.corpus, args.golden, *args.profiles):
        if not path.exists():
            parser.error(f"not found: {path}")
    items = load_golden(args.golden)
    problems = validate(items, args.corpus)
    if problems:
        parser.error("golden set is invalid: " + "; ".join(problems[:5]))
    if args.limit:
        items = items[: args.limit]
    profiles = [settings.with_profile(path) for path in args.profiles] or [settings]
    runs = run_benchmark(profiles, args.corpus, items, ttl_seconds=args.ttl,
                         progress=lambda message: print(message, file=sys.stderr))
    fingerprint = dataset_fingerprint(args.golden)
    rows = [run.ledger_row(str(args.golden), fingerprint) for run in runs]
    if not args.no_record and not args.limit:
        ledger = record_runs(args.ledger, rows)
        args.ledger.with_name("RESULTS.md").write_text(render_markdown(ledger), encoding="utf-8")
        details = args.ledger.parent / "runs"
        details.mkdir(parents=True, exist_ok=True)
        for run in runs:
            (details / f"{run.profile}.json").write_text(json.dumps(run_details(run), indent=2), encoding="utf-8")
    print(json.dumps([{"profile": run.profile, "metrics": run.summary, "failures": run.failures} for run in runs],
                     indent=2))


def _components() -> dict[str, list[str]]:
    from contextly.generation.generator import GENERATORS
    from contextly.generation.reranker import RERANKERS
    from contextly.generation.rewrite import REWRITERS
    from contextly.indexing.embeddings import EMBEDDERS
    from contextly.ingestion.strategies import chunker_names
    from contextly.prompts import available_versions, prompt_names
    from contextly.retrieval.base import RETRIEVERS

    return {
        "embedder": EMBEDDERS.names(),
        "chunker": chunker_names(),
        "retriever": RETRIEVERS.names(),
        "query_rewrite": REWRITERS.names(),
        "reranker": RERANKERS.names(),
        "generator": GENERATORS.names(),
        "prompts": [f"{name}@{version}" for name in prompt_names() for version in available_versions(name)],
    }


if __name__ == "__main__":
    main()
