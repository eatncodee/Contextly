"""Kill ingest workers at random while uploads run, then prove nothing was lost.

Starts its own API and workers against real Redis and Postgres, uploads two
versions of each document, and kills workers with SIGKILL throughout: the whole
worker, or only one of its children (the job, or RQ's scheduler). Passes only if
enough were killed, every accepted job ends, no upload failed, no file is left
behind, and each document holds exactly the chunks of its latest upload. It does
not stop the API, Redis, or Postgres.

    DATABASE_URL=... REDIS_URL=... python scripts/crash_test.py --documents 100
"""

from __future__ import annotations

import argparse
import json
import os
import random
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from redis import Redis
from rq import Queue

MAIN = "from contextly import main; main()"
# Hash embeddings are instant. The pause makes a kill land inside a job as often as real embedding would.
WORKER = """
import os, time
from contextly.jobs import redis_queue
from contextly.indexing.embeddings import HashEmbedder
embed = HashEmbedder.embed_documents
HashEmbedder.embed_documents = lambda self, texts: (time.sleep(float(os.environ["PAUSE"])), embed(self, texts))[1]
from contextly import main
main()
"""


def tree(pid: int) -> list[int]:
    try:
        children = Path(f"/proc/{pid}/task/{pid}/children").read_text(encoding="utf-8").split()
    except OSError:
        return []
    return [pid, *(found for child in children for found in tree(int(child)))]


def kill_one_child(process: subprocess.Popen, rng: random.Random) -> bool:
    children = tree(process.pid)[1:]
    if not children:
        return False
    try:
        os.kill(rng.choice(children), signal.SIGKILL)
    except ProcessLookupError:
        return False
    return True


def kill(process: subprocess.Popen) -> None:
    for pid in tree(process.pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            continue
    process.wait()


def document(number: int, version: int) -> bytes:
    sections = "\n".join(f"## Part {part}\n\nitem{number} version{version} part{part}.\n" for part in range(6))
    return f"# Document {number}\n\n{sections}".encode()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--documents", type=int, default=100, help="each is uploaded twice")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--kill-every", type=float, default=2.0)
    parser.add_argument("--min-kills", type=int, default=5, help="fewer than this proves nothing, so the test fails")
    parser.add_argument("--pause", type=float, default=0.3)
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--timeout", type=float, default=420)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    collection = f"crash_{uuid.uuid4().hex[:8]}"

    with TemporaryDirectory() as folder:
        env = {
            **os.environ, "EMBEDDING_PROVIDER": "local-hash", "VECTOR_STORE": "pgvector", "JOB_QUEUE": "redis", "CHUNKER": "section",
            "GENERATOR": "extractive", "GEMINI_API_KEY": "", "LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": "", "QUERY_LOG_PATH": "",
            "COLLECTION_NAME": collection, "UPLOAD_DIR": f"{folder}/uploads", "RATE_LIMIT_PER_MINUTE": "1000000",
            "MAX_QUEUED_JOBS": "100000", "LOG_LEVEL": "WARNING", "PAUSE": str(args.pause),
        }
        log = Path(folder, "log").open("w", encoding="utf-8")  # noqa: SIM115 - closed below, after the processes

        def start(code: str, *command: str) -> subprocess.Popen:
            return subprocess.Popen([sys.executable, "-c", code, *command], env=env, stderr=log, stdout=log)

        api = start(MAIN, "serve", "--port", str(args.port))
        workers = [start(WORKER, "worker") for _ in range(args.workers)]
        kills = child_kills = 0
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", timeout=30) as client:
                for _ in range(100):
                    try:
                        client.get("/health").raise_for_status()
                        break
                    except httpx.TransportError:
                        time.sleep(0.2)
                started = time.monotonic()
                next_kill = started + args.kill_every
                jobs: dict[str, tuple[int, int]] = {}
                pending = [(number, version) for version in (1, 2) for number in range(args.documents)]
                states: dict[str, dict] = {}
                last_kill = started
                while pending or len(states) < len(jobs):
                    for number, version in pending[:10]:
                        files = {"file": (f"doc-{number}.md", document(number, version))}
                        accepted = client.post("/ingest", files=files).raise_for_status().json()
                        jobs[accepted["job_id"]] = (number, version)
                    pending = pending[10:]
                    for job_id in jobs.keys() - states.keys():
                        state = client.get(f"/jobs/{job_id}").raise_for_status().json()
                        if state["status"] in {"succeeded", "failed"}:
                            states[job_id] = state
                    # Kill only while there is work, so every kill can hurt. Stop early enough for the last recovery.
                    if time.monotonic() >= next_kill and len(states) < 0.8 * len(jobs):
                        victim = rng.randrange(len(workers))
                        if rng.random() < 0.4:
                            child_kills += kill_one_child(workers[victim], rng)
                        else:
                            kill(workers[victim])
                            workers[victim] = start(WORKER, "worker")
                            kills += 1
                        last_kill = time.monotonic()
                        next_kill = time.monotonic() + args.kill_every
                    if time.monotonic() - started > args.timeout:
                        break
                    time.sleep(0.1)
                elapsed = time.monotonic() - started
                recovery = time.monotonic() - last_kill
                uploads = Path(folder, "uploads")
                while any(uploads.iterdir()) and time.monotonic() - started < elapsed + 45:  # workers clean up when idle
                    time.sleep(0.5)
        finally:
            for process in [*workers, api]:
                kill(process)
            log.close()

        from contextly.config import Settings
        from contextly.indexing.base import open_store
        from contextly.indexing.embeddings import HashEmbedder

        store = open_store(
            Settings(vector_store="pgvector", database_url=os.environ["DATABASE_URL"], collection_name=collection), HashEmbedder()
        )
        found: dict[str, list[str]] = {}
        for chunk in store.scan():
            found.setdefault(str(chunk.metadata["source"]), []).append(chunk.text)
        store.reset()
        wrong = [
            number
            for number in range(args.documents)
            if len(texts := found.get(f"doc-{number}.md", [])) != 6 or not all("version2" in text for text in texts)
        ]
        leftovers = len(list(uploads.iterdir()))
        with Redis.from_url(os.environ["REDIS_URL"]) as redis:
            Queue(f"contextly-ingest-{collection}", connection=redis, serializer="json").delete(delete_jobs=True)
            for key in redis.scan_iter(f"*{collection}*"):
                redis.delete(key)

    failed = [state["error"]["code"] for state in states.values() if state["status"] == "failed"]
    attempts = [state["attempts"] for state in states.values()]
    report = {
        "accepted": len(jobs),
        "finished": len(states),
        "lost": len(jobs) - len(states),
        "failed": sorted(failed),
        "wrong_documents": wrong,
        "leftover_uploads": leftovers,
        "workers": args.workers,
        "workers_killed": kills,
        "children_killed": child_kills,
        "jobs_retried": sum(1 for count in attempts if count > 1),
        "max_attempts": max(attempts, default=0),
        "seconds": round(elapsed, 1),
        "seconds_from_last_kill_to_last_job": round(recovery, 1),
    }
    print(json.dumps(report, indent=2))
    if args.out:
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    enough = kills + child_kills >= args.min_kills
    sys.exit(0 if enough and not (report["lost"] or failed or wrong or leftovers) else 1)


if __name__ == "__main__":
    main()
