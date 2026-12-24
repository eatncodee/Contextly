"""Measure uploads and queries against a running Contextly server, from outside it.

Works with an API that ingests before replying (200) and one that queues the
work (202 with a `status_url`), so the same run compares the two.

    python scripts/bench_ingest.py --url http://127.0.0.1:8000 --label sync --out run.json

Phases: queries with nothing else running, then the same query load while
uploads run. An upload is complete when its chunks are searchable.
"""

from __future__ import annotations

import argparse
import json
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

QUERIES = (
    "What is a DaemonSet?",
    "How do I limit a Pod to specific nodes?",
    "What does a liveness probe do?",
    "How are Secrets stored?",
)


def documents(corpus: Path, count: int, pages: int) -> list[tuple[str, bytes]]:
    """`count` documents of `pages` corpus pages each. Only the title is new in each run, so leave `EMBEDDING_CACHE_PATH` unset."""
    files = sorted(corpus.rglob("*.md"))
    run = uuid.uuid4().hex[:8]
    built = []
    for number in range(count):
        parts = [files[(number * pages + offset) % len(files)].read_text(encoding="utf-8") for offset in range(pages)]
        built.append((f"bench-{run}-{number}.md", f"# Bench {run} {number}\n\n{chr(10).join(parts)}".encode()))
    return built


def upload(client: httpx.Client, name: str, body: bytes) -> dict:
    started = time.perf_counter()
    response = client.post("/ingest", files={"file": (name, body, "text/markdown")})
    replied = time.perf_counter()
    response.raise_for_status()
    payload = response.json()
    status = "failed" if payload.get("failed") else "succeeded"
    if response.status_code == 202:
        while True:
            polled = client.get(payload["status_url"])
            if polled.status_code == 429:
                time.sleep(1)
                continue
            status = polled.raise_for_status().json()["status"]
            if status in {"succeeded", "failed"}:
                break
            time.sleep(0.2)
    return {"reply_ms": (replied - started) * 1000, "complete_ms": (time.perf_counter() - started) * 1000, "status": status}


def query_until(client: httpx.Client, stop: threading.Event) -> list[float]:
    times = []
    turn = 0
    while not stop.is_set():
        started = time.perf_counter()
        client.post("/query", json={"question": QUERIES[turn % len(QUERIES)]}).raise_for_status()
        times.append((time.perf_counter() - started) * 1000)
        turn += 1
        stop.wait(0.1)
    return times


def summary(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "p50": round(statistics.median(ordered), 1),
        "p95": round(ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))], 1),
        "max": round(ordered[-1], 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--label", required=True)
    parser.add_argument("--corpus", type=Path, default=Path("evals/k8s/corpus"))
    parser.add_argument("--documents", type=int, default=24)
    parser.add_argument("--pages", type=int, default=4, help="corpus pages per document")
    parser.add_argument("--uploaders", type=int, default=8)
    parser.add_argument("--idle-seconds", type=float, default=8)
    parser.add_argument("--no-queries", action="store_true", help="measure ingestion alone")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    docs = documents(args.corpus, args.documents, args.pages)
    with httpx.Client(base_url=args.url, timeout=300) as client, ThreadPoolExecutor(args.uploaders + 1) as pool:
        upload(client, *documents(args.corpus, 1, 1)[0])  # load models before timing
        client.post("/query", json={"question": QUERIES[0]}).raise_for_status()

        stop = threading.Event()
        if args.no_queries:
            stop.set()
        idle = pool.submit(query_until, client, stop)
        time.sleep(0 if args.no_queries else args.idle_seconds)
        stop.set()
        idle_times = idle.result()

        if not args.no_queries:
            stop = threading.Event()
        busy = pool.submit(query_until, client, stop)
        started = time.perf_counter()
        uploads = list(pool.map(lambda doc: upload(client, *doc), docs))
        elapsed = time.perf_counter() - started
        stop.set()
        busy_times = busy.result()

    done = sum(1 for item in uploads if item["status"] == "succeeded")
    report = {
        "label": args.label,
        "documents": args.documents,
        "median_document_bytes": int(statistics.median(len(body) for _, body in docs)),
        "uploaders": args.uploaders,
        "succeeded": done,
        "upload_reply_ms": summary([item["reply_ms"] for item in uploads]),
        "upload_complete_ms": summary([item["complete_ms"] for item in uploads]),
        "documents_per_minute": round(done / elapsed * 60, 1),
    }
    if not args.no_queries:
        report |= {"query_idle_ms": summary(idle_times), "query_during_ingest_ms": summary(busy_times)}
    print(json.dumps(report, indent=2))
    if args.out:
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
