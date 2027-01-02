"""Command line for ingest, query, eval, stats, and serve."""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import replace
from pathlib import Path

from contextly.app import ProductionRAG
from contextly.compare import evaluate_chunker, record_chunker_result
from contextly.config import load_settings
from contextly.indexing.filters import MetadataFilter, parse_filter_expression
from contextly.logs import configure_logging


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="contextly")
    parser.add_argument("--profile", type=Path, help="Pipeline profile TOML. Overrides the environment.")
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="Chunk a file or directory and write the ANN index")
    ingest.add_argument("path", type=Path)
    ingest.add_argument("--chunker", help="fixed, fixed-overlap, section, recursive, semantic, parent-child, agentic")
    ingest.add_argument("--tenant", default="public", help="Tenant that owns these documents")
    ingest.add_argument("--acl", default="*", help="Comma-separated groups allowed to read them (* = whole tenant)")

    query = sub.add_parser("query", help="Filter, search, rerank, and answer")
    query.add_argument("question")
    query.add_argument("--filter", default="", help="source:file.md file_type:md")
    query.add_argument("--source")
    query.add_argument("--section")
    query.add_argument("--file-type")
    query.add_argument("--top-k", type=int)
    query.add_argument("--rewrite", choices=("off", "heuristic", "gemini"))
    query.add_argument("--tenant", help="Answer as this tenant (default: operator view of every tenant)")
    query.add_argument("--groups", default="", help="Comma-separated ACL groups for --tenant")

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
    bench.add_argument("--resume", action="store_true", help="Skip profiles already recorded for this dataset")

    gate = sub.add_parser("gate", help="Fail when the golden-set metrics regress against the baseline")
    gate.add_argument("--profile-file", type=Path, default=Path("profiles/ci.toml"))
    gate.add_argument("--baseline", type=Path, default=Path("results/baseline.json"))
    gate.add_argument("--corpus", type=Path, default=Path("evals/k8s/corpus"))
    gate.add_argument("--golden", type=Path, default=Path("evals/k8s/golden.jsonl"))
    gate.add_argument("--tolerance", type=float, default=0.02)
    gate.add_argument("--report", type=Path, help="Write the Markdown comparison here")
    gate.add_argument("--update-baseline", action="store_true")

    ask = sub.add_parser("ask", help="Ask the research agent; pass --thread to continue a conversation")
    ask.add_argument("message")
    ask.add_argument("--thread", help="Conversation id from a previous answer")
    ask.add_argument("--tenant", default="public", help="Tenant whose documents the agent may read")
    ask.add_argument("--groups", default="", help="Comma-separated ACL groups")

    agent_eval = sub.add_parser("agent-eval", help="Score the agent on compound, mixed, and follow-up tasks")
    agent_eval.add_argument("--corpus", type=Path, default=Path("evals/k8s/corpus"))
    agent_eval.add_argument("--golden", type=Path, default=Path("evals/k8s/golden.jsonl"))
    agent_eval.add_argument("--followups", type=Path, default=Path("evals/k8s/agent_followups.jsonl"))
    agent_eval.add_argument("--split", choices=("development", "sealed"),
                            help="Run the frozen agent benchmark offline instead, with the production profile unless "
                                 "--profile is given. JSON goes to stdout, and to --out when it is given")
    agent_eval.add_argument("--out", type=Path, help="Default: results/agent.json, or stdout only with --split")

    opt = sub.add_parser("optimize", help="Search pipeline configs on a dev split; verify the winner on held-out test items")
    opt.add_argument("--base", type=Path, default=Path("profiles/autopilot-base.toml"))
    opt.add_argument("--corpus", type=Path, default=Path("evals/k8s/corpus"))
    opt.add_argument("--golden", type=Path, default=Path("evals/k8s/golden.jsonl"))
    opt.add_argument("--eta", type=int, default=3)
    opt.add_argument("--quick", action="store_true", help="A 12-config space for a fast check")
    opt.add_argument("--out", type=Path, default=Path("results/optimize.json"))
    opt.add_argument("--profile-out", type=Path, default=Path("profiles/optimized.toml"))

    mine_cmd = sub.add_parser("mine-logs", help="Turn the query audit log into a review queue of likely gaps")
    mine_cmd.add_argument("log", type=Path, help="QUERY_LOG_PATH JSONL")
    mine_cmd.add_argument("--out", type=Path, default=Path(".contextly/review_queue.jsonl"),
                          help="Holds raw user questions; the default location is git-ignored")
    mine_cmd.add_argument("--low-score", type=float, default=0.3, help="Top score below this counts as low confidence")

    promote_cmd = sub.add_parser("promote", help="Append reviewed queue entries to the golden set")
    promote_cmd.add_argument("queue", type=Path)
    promote_cmd.add_argument("--golden", type=Path, default=Path("evals/k8s/golden.jsonl"))
    promote_cmd.add_argument("--corpus", type=Path, default=Path("evals/k8s/corpus"))
    promote_cmd.add_argument("--tenant", action="append", default=["public"],
                             help="Also promote this tenant's questions (repeatable)")

    diagnose_cmd = sub.add_parser("diagnose", help="Show which pipeline stage loses each question in a recorded run")
    diagnose_cmd.add_argument("run", type=Path, help="results/runs/<profile>.json")

    calibrate = sub.add_parser("calibrate", help="Sweep abstention thresholds over a recorded bench run")
    calibrate.add_argument("run", type=Path, help="results/runs/<profile>.json")
    calibrate.add_argument("--golden", type=Path, default=Path("evals/k8s/golden.jsonl"),
                           help="Choose the threshold on its dev split and report the held-out test split")

    golden = sub.add_parser("golden-check", help="Validate that every gold quote exists in its source file")
    golden.add_argument("--corpus", type=Path, default=Path("evals/k8s/corpus"))
    golden.add_argument("--golden", type=Path, default=Path("evals/k8s/golden.jsonl"))

    sub.add_parser("stats", help="Show index size and ANN settings")
    sub.add_parser("components", help="List every registered implementation for each stage")
    sub.add_parser("reset", help="Delete the active vector collection")

    serve = sub.add_parser("serve", help="Run the HTTP API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    sub.add_parser("worker", help="Index queued uploads (JOB_QUEUE=redis). Run as many as you need")

    args = parser.parse_args(argv)
    if args.command == "components":
        print(json.dumps(_components(), indent=2))
        return
    if args.command == "mine-logs":
        from contextly.evaluation.mining import mine, read_log, write_queue

        queue = mine(read_log(args.log), low_score=args.low_score)
        written = write_queue(args.out, queue, existing=args.out)
        reasons: dict[str, int] = {}
        for item in queue:
            for reason in item.reasons:
                reasons[reason] = reasons.get(reason, 0) + item.seen
        print(json.dumps({"queue": str(args.out), "entries": written, "by_reason": reasons}, indent=2))
        return
    if args.command == "promote":
        from contextly.evaluation.golden import GoldenItem, load_golden, validate
        from contextly.evaluation.mining import promote, read_log

        existing = load_golden(args.golden)
        rows = promote(read_log(args.queue), {item.id for item in existing}, frozenset(args.tenant))
        try:
            candidates = [GoldenItem.from_dict(row) for row in rows]
        except (KeyError, TypeError, ValueError) as exc:
            parser.error(f"a reviewed entry is malformed ({type(exc).__name__}: {exc}); evidence needs source and quote")
        problems = validate(candidates, args.corpus)
        if problems:
            parser.error("reviewed entries are invalid: " + "; ".join(problems[:5]))
        with args.golden.open("a", encoding="utf-8") as stream:
            stream.writelines(json.dumps(row) + "\n" for row in rows)
        print(json.dumps({"promoted": [row["id"] for row in rows], "golden": str(args.golden)}, indent=2))
        return
    if args.command == "diagnose":
        from contextly.evaluation.diagnose import diagnose, render

        diagnosis = diagnose(json.loads(args.run.read_text(encoding="utf-8")))
        print(render(diagnosis, args.run.stem))
        print(json.dumps(diagnosis, indent=2))
        return
    if args.command == "calibrate":
        from dataclasses import asdict

        from contextly.evaluation.calibration import choose, operating_point, sweep
        from contextly.evaluation.golden import load_golden, stable_split

        details = json.loads(args.run.read_text(encoding="utf-8"))
        dev_items, test_items = stable_split(load_golden(args.golden))
        dev_ids, test_ids = {i.id for i in dev_items}, {i.id for i in test_items}
        dev_rows = [row for row in details if row.get("id") in dev_ids]
        test_rows = [row for row in details if row.get("id") in test_ids]
        points = sweep(dev_rows)
        best = choose(points)
        held_out = operating_point(test_rows, best.threshold)
        print(json.dumps({
            "chosen_on": f"dev ({len(dev_rows)} items)",
            "recommended": asdict(best),
            "held_out_test": {"items": len(test_rows), **asdict(held_out)},
            "dev_curve": [asdict(point) for point in points],
        }, indent=2))
        return
    if args.command == "golden-check":
        _golden_check(args.golden, args.corpus)
        return
    if args.profile and not args.profile.exists():
        parser.error(f"profile not found: {args.profile}")
    if args.command == "agent-eval" and args.split:
        _agent_benchmark(parser, args)
        return
    settings = load_settings(args.profile)
    # One-shot commands stay quiet unless asked: `bench` alone would log 160 queries per profile.
    default_level = "INFO" if args.command in {"serve", "worker"} else "WARNING"
    try:
        configure_logging(settings.log_level or default_level, settings.log_format)
    except ValueError as exc:
        parser.error(str(exc))
    if args.command == "worker":
        try:
            from contextly.jobs.redis_queue import run_worker
        except ImportError:
            parser.error("the worker needs `uv sync --extra queue`")
        try:
            run_worker(settings)
        except ValueError as exc:
            parser.error(str(exc))
        return
    if args.command in {"bench", "gate", "agent-eval", "optimize"} and settings.embedding_cache_path is None:
        settings = replace(settings, embedding_cache_path=Path(".contextly/embeddings.db"))
    if args.command == "bench":
        _bench(parser, args, settings)
        return
    if args.command == "gate":
        _gate(parser, args, settings)
        return
    if args.command == "optimize":
        _optimize(args, settings)
        return
    if args.command == "agent-eval":
        _agent_eval(args, settings)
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

    if args.command == "ask":
        from contextly.agent.graph import build_agent

        reply = build_agent(rag).ask(args.message, thread_id=args.thread, principal=_principal(args.tenant, args.groups))
        print(json.dumps({
            "thread": reply.thread_id,
            "run": reply.run_id,
            "answer": reply.answer,
            "questions": reply.questions,
            "citations": [citation.as_dict() for citation in reply.citations],
            "trace": reply.trace,
            "stopped": reply.stopped,
        }, indent=2))
        return

    if args.command == "ingest":
        if not args.path.exists():
            parser.error(f"path not found: {args.path}")
        report = rag.ingest(args.path, tenant=args.tenant, acl=args.acl.split(","))
        print(
            json.dumps(
                {
                    "sources": report.sources,
                    "chunks_written": report.chunks_written,
                    "embedding_provider": report.embedding_provider,
                    "chunker": report.chunker,
                    "tenant": report.tenant,
                    "failed": report.failed,
                    "superseded": report.superseded,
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
        result = rag.query(
            args.question,
            filters=filters,
            top_k=args.top_k,
            principal=_principal(args.tenant, args.groups) if args.tenant else None,
        )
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
            try:
                scores = rag.evaluate_result(
                    result,
                    ground_truth=row.get("ground_truth"),
                    relevant_section=row.get("relevant_section"),
                    relevant_chunk_ids=row.get("relevant_chunk_ids"),
                    evaluator=args.evaluator,
                )
            except ValueError as exc:
                reports.append({"question": row["question"], "answer": result.answer, "error": str(exc)})
                continue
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

        try:
            api = create_app(rag=rag)
        except (ImportError, ValueError) as exc:
            parser.error(str(exc))
        # RequestLog writes the access line. Uvicorn's own would print raw paths, which contain filenames,
        # and its WebSocket line ignores access_log, so upgrades are off: there are no such routes.
        uvicorn.run(api, host=args.host, port=args.port, log_config=None, access_log=False, ws="none")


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
    fingerprint = dataset_fingerprint(args.golden)
    hashes = {path: hashlib.sha256(path.read_bytes()).hexdigest()[:12] for path in args.profiles}
    pairs = [(settings.with_profile(path), hashes[path]) for path in args.profiles] or [(settings, "env")]
    if args.resume and args.ledger.exists():
        done = {
            (row.get("profile"), row.get("profile_hash"))
            for row in json.loads(args.ledger.read_text(encoding="utf-8"))
            if row.get("dataset_fingerprint") == fingerprint
        }
        skipped = [s.profile for s, digest in pairs if (s.profile, digest) in done]
        pairs = [(s, digest) for s, digest in pairs if (s.profile, digest) not in done]
        if skipped:
            print(f"resume: skipping {len(skipped)} recorded profile(s): {', '.join(skipped)}", file=sys.stderr)
    by_name = {s.profile or "env": digest for s, digest in pairs}
    record = not args.no_record and not args.limit

    def checkpoint(run) -> None:
        if not record:
            return
        row = {**run.ledger_row(str(args.golden), fingerprint), "profile_hash": by_name.get(run.profile, "")}
        ledger = record_runs(args.ledger, [row])
        args.ledger.with_name("RESULTS.md").write_text(render_markdown(ledger), encoding="utf-8")
        details = args.ledger.parent / "runs"
        details.mkdir(parents=True, exist_ok=True)
        (details / f"{run.profile}.json").write_text(json.dumps(run_details(run), indent=2), encoding="utf-8")

    runs = run_benchmark([s for s, _ in pairs], args.corpus, items, ttl_seconds=args.ttl,
                         progress=lambda message: print(message, file=sys.stderr), on_run=checkpoint)
    print(json.dumps([{"profile": run.profile, "metrics": run.summary, "failures": run.failures} for run in runs],
                     indent=2))


def _gate(parser: argparse.ArgumentParser, args: argparse.Namespace, settings) -> None:
    import sys

    from contextly.bench import run_benchmark
    from contextly.evaluation.golden import dataset_fingerprint, load_golden, validate
    from contextly.gate import compare, render

    items = load_golden(args.golden)
    problems = validate(items, args.corpus)
    if problems:
        parser.error("golden set is invalid: " + "; ".join(problems[:5]))
    profile = settings.with_profile(args.profile_file)
    run = run_benchmark([profile], args.corpus, items, progress=lambda m: print(m, file=sys.stderr))[0]
    fingerprint = dataset_fingerprint(args.golden)
    if not args.update_baseline and not args.baseline.exists():
        parser.error(f"no baseline at {args.baseline}; record one deliberately with --update-baseline")
    if args.update_baseline:
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        args.baseline.write_text(
            json.dumps({"profile": run.profile, "dataset_fingerprint": fingerprint, "metrics": run.summary}, indent=2)
            + "\n",
            encoding="utf-8",
        )
        print(f"baseline written to {args.baseline}")
        return
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    checks = compare(baseline["metrics"], run.summary, args.tolerance)
    report = render(checks, run.profile, args.tolerance)
    stale = baseline.get("dataset_fingerprint") != fingerprint
    if stale:
        report += "\n**The golden set changed since the baseline was recorded.** Re-record it with `--update-baseline`.\n"
    print(report)
    if args.report:
        args.report.write_text(report, encoding="utf-8")
    if stale or any(check.regressed for check in checks):
        raise SystemExit(1)


def _agent_benchmark(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    import sys

    from contextly.agent.benchmark import benchmark_settings, load_split, report, run_tasks

    configure_logging("WARNING", "text")
    try:
        settings = benchmark_settings(args.profile or Path("profiles/production.toml"))
        tasks = load_split(args.split)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    outcomes = run_tasks(settings, tasks, progress=lambda done, total: print(f"{done}/{total}", file=sys.stderr))
    text = json.dumps(report(args.split, settings, outcomes), indent=2) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text, end="")


def _agent_eval(args: argparse.Namespace, settings) -> None:
    from dataclasses import asdict

    from contextly.agent.evaluate import compound_tasks, load_followups, run_agent_eval, summarize
    from contextly.evaluation.golden import load_golden

    tasks = compound_tasks(load_golden(args.golden))
    if args.followups.exists():
        tasks += load_followups(args.followups)
    results = run_agent_eval(settings, args.corpus, tasks)
    summary = summarize(results)
    args.out = args.out or Path("results/agent.json")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"profile": settings.profile or "env", "summary": summary}, indent=2) + "\n", encoding="utf-8")
    details = args.out.parent / "runs" / "agent.json"
    details.parent.mkdir(parents=True, exist_ok=True)
    details.write_text(json.dumps([asdict(result) for result in results], indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


def _principal(tenant: str, groups: str):
    from contextly.security import Principal

    return Principal(tenant=tenant, groups=tuple(g.strip().lower() for g in groups.split(",") if g.strip()))


def _optimize(args: argparse.Namespace, settings) -> None:
    import sys
    from dataclasses import asdict

    from contextly.evaluation.golden import dataset_fingerprint, load_golden
    from contextly.optimize import DEFAULT_SPACE, optimize, profile_toml, to_settings

    base = settings.with_profile(args.base)
    space = DEFAULT_SPACE
    if args.quick:
        space = {"retriever": ["dense", "hybrid"], "reranker": ["none", "hybrid", "cross-encoder"],
                 "candidate_k": [20], "top_k": [3, 5], "chunking": [("section", 800, 120)]}
    result = optimize(base, args.corpus, load_golden(args.golden), space=space, eta=args.eta,
                      progress=lambda message: print(message, file=sys.stderr))
    assert result.winner is not None
    winner = to_settings(base, result.winner.config)
    report = {
        "dataset_fingerprint": dataset_fingerprint(args.golden),
        "dev_size": result.dev_size,
        "test_size": result.test_size,
        "configs": len([t for t in result.trials if t.rung == 0]),
        "trials": len(result.trials),
        "winner": {"config": result.winner.config, "dev": result.winner.metrics, "test": result.test_metrics,
                   "generalization_gap": result.generalization_gap},
        "pareto": [asdict(trial) for trial in result.pareto],
        "pareto_rung0": [asdict(trial) for trial in result.pareto_rung0],
        "trials_detail": [asdict(trial) for trial in result.trials],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, default=list) + "\n", encoding="utf-8")
    note = (f"Autopilot winner: dev quality {result.winner.quality:.3f}, held-out test "
            f"{result.test_metrics.get('quality', 0):.3f} over {result.test_size} unseen items.")
    args.profile_out.parent.mkdir(parents=True, exist_ok=True)
    args.profile_out.write_text(profile_toml(winner, "optimized", note), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "trials_detail"}, indent=2, default=list))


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
