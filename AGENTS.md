# Agent instructions

Read `docs/VISION.md` for where the project is going and `docs/BLUEPRINT.md`
for what the system does today. Update `docs/BLUEPRINT.md` in the same change
whenever behavior changes.

## Invariants

- **Answers cite or decline.** Every answer carries `citations` for the
  chunks it used: source, section path, chunk index, and the passage text.
  When the indexed documents do not contain the answer, the reply is exactly
  "No. The indexed documents do not contain information about that." and the
  citation list is empty. No outside knowledge, no inferred facts.
- **Metadata filters run inside the store** (Chroma `where`, pgvector
  `WHERE`) before the ANN probe, never as a Python loop afterward.
- **One embedder per collection.** The store raises `IndexMismatch` when the
  embedding provider or dimension differs.
- **Re-ingesting a source replaces its chunks** in one step, through
  `VectorIndex.replace_source`. The upload accepted last wins, not the one that
  finishes last.
- **Offline must work.** Ingest, query, the deterministic metrics, and the
  test suite run with no API key.
- **New strategies go behind a port.** Register an implementation by name;
  do not branch on strategy names inside callers.
- **Numbers or it didn't happen.** A change to chunking, retrieval, reranking,
  or prompting records its eval result in the ledger.

## Layout

Dependencies point downward. Do not import a layer from a layer below it.

- `domain.py` holds records only: no files, network, or index.
- `text.py` has token and sentence helpers, with no I/O.
- `config.py` holds environment and index settings.
- `registry.py` has the named builders every stage registers with.
- `prompts/` holds versioned prompt files (`<name>/<version>.toml`). Add a new version; never edit one in place.
- `indexing/` has embeddings, metadata filters, the `VectorIndex` port, Chroma, and pgvector.
- `retrieval/` has the `Retriever` port: dense, bm25, and hybrid RRF.
- `ingestion/` covers loading and chunking. `ingest_path` is the write path.
- `jobs/` runs uploads in the background: the `JobQueue` port, the queues, and the one runner they all call. It sits above `ingestion/` and below `app.py`.
- `generation/` covers query rewrite, rerank, grounded generation, and the query pipeline.
- `evaluation/` has the evaluators.
- `resilience.py` (retry, breaker, budget, rate limit), `sandbox.py` (TTL environments), and `security.py` (principals, tenant scoping) are cross-cutting helpers.
- `rate_limit.py` shares request limits between API processes through Redis.
- `redis_client.py` opens every Redis connection.
- `logs.py` holds structured logging. It imports nothing from the project, so any layer may use it.
- `compare.py` is the legacy chunker harness; `bench.py` and `gate.py` run the golden-set benchmark and the CI gate.
- `agent/` is the LangGraph research agent. It sits above `app.py` and calls `ProductionRAG` only.
- `app.py` holds `ProductionRAG`, the only object the interfaces construct.
- `interfaces/` has the CLI, HTTP API, and chat page.
- `tests/` mirrors the packages.

## Commands

```bash
uv sync --extra local --extra agent --extra queue   # add --extra monitoring for RAGAS + Langfuse
uv run ruff check src tests
uv run mypy
uv run pytest
uv run contextly ingest examples/corpus
uv run contextly query "How long do customers have to request a refund?"
uv run contextly eval examples/eval_set.json
uv run contextly golden-check
uv run contextly worker   # JOB_QUEUE=redis
uv run contextly bench profiles/ladder/*.toml
uv run contextly gate
uv run contextly ask "What is a DaemonSet? How do I limit it to some nodes?"
uv run contextly components
uv run contextly --profile profiles/baseline.toml query "..."
```

Set `EMBEDDING_PROVIDER=local-hash` to keep a run offline when a Gemini key
is present.

## Evaluation rules

- `evals/k8s/golden.jsonl` evidence must stay verbatim; `golden-check` runs in CI.
- A retrieval, chunking, reranking, or prompt change runs `bench` and records the ledger row.
- If the gate fails, fix the regression or update the baseline in the same PR, with the reason in the PR description.

## Workflow

- Work on a branch and open a PR. Never push to `main`.
- Keep commits small, one logical change each.
- Before a PR, run ruff, mypy, and pytest. All three must pass.
- When something breaks in a way worth remembering, add a write-up under
  `docs/incidents/`.

## Lessons and checks

- A log call wrote the user's raw question, and no INFO line was ever shown
  because logging was not configured. Log through `contextly.logs.get_logger`
  with a literal event and fields from `logs.FIELDS`; never add a field that
  can hold user content. Checked by `tests/test_logs.py` and ruff `T20`, `LOG`,
  `G`, `BLE`, `S110`.
- Replacing a document was a delete and then an insert, so a crash lost it, and
  its lock worked in one process only (INC-005). Keep atomicity and ordering in
  the store, never in a Python lock around it, and take a version before
  waiting for any lock. Checked by
  `tests/indexing/test_source_versions.py`.
- Skipping an unchanged upload needs every setting that affects ingestion in
  `jobs/runner.py` `INGEST_SETTINGS`, and `INGEST_REVISION` raised when ingest
  code changes what is stored. `tests/jobs/test_runner.py` fails until a new
  setting is classified.
- Uploading a scan or a blank file over a document erased it and reported
  success, and tables in DOCX files were dropped. Content that is lost must be
  an error. Checked by
  `test_a_file_without_text_fails_and_does_not_erase_the_document` and
  `test_docx_tables_are_read_where_they_stand`.
- Comments in code blocks were taken for headings, so one chunk in five of the
  evaluation corpus was cited under a section that does not exist. No golden-set
  metric looks at section paths. Checked by
  `test_a_comment_in_a_code_block_is_not_a_heading`.
- A cleanup deleted every old folder in a configurable directory. Delete only
  what the code itself created, matched by name and content. Checked by
  `tests/jobs/test_uploads.py`.
- Uploads over 5,461 chunks failed on Chroma, and an index over 32,766 chunks
  could not be listed (INC-009). Small fixtures hid both. In `chroma.py`, read
  rows through `_get` and write through `upsert`, which work in batches and stay
  consistent. Checked by `test_no_operation_exceeds_what_chroma_takes_at_once`
  and `test_a_read_during_a_replace_never_misses_the_document`.
- A store kept one Postgres connection forever, so one restart broke every
  later request. In `pgvector.py`, use `_reading()` and `_writing()`, which
  reconnect. Checked by `tests/indexing/test_pgvector_reconnect.py`.
- Evaluations ignored files that failed to index, so they could score part of a
  corpus. Call `.whole()` on the ingest report before scoring. Checked by
  `tests/test_incomplete_corpus.py`.
- `optimize` and the agent evaluation left a table with document text in Postgres
  after every run, because each caller had to remember the cleanup. A sandbox now
  drops what its `settings()` handed out. Checked by
  `tests/test_evaluations_leave_nothing.py`.
- Two API keys can share a name. Identify a caller by `Principal.key_digest`,
  never by `key_id`. Checked by `tests/interfaces/test_jobs_api.py`.
- RQ's defaults left a dead worker's job waiting for over 7 minutes, because
  idle workers look for lost jobs only when they wake. The timings in
  `jobs/redis_queue.py` depend on each other. Checked by
  `test_a_dead_workers_job_restarts_within_three_minutes`; also run
  `scripts/crash_test.py` after changing them.
- We claimed JSON payloads stop code execution from Redis, but RQ imports any
  function name it finds there. Treat everything read from Redis as untrusted:
  workers run `execute` only and build file paths themselves. Checked by
  `test_a_worker_runs_no_other_function_named_in_redis` and
  `test_a_job_cannot_point_a_worker_at_another_file`.
- RQ can drop a job when a process or Redis stops between two of its writes
  (INC-006). `_reconcile` in `jobs/redis_queue.py` finds such jobs, so keep
  every accepted job in its open-jobs set. Checked by
  `test_a_job_that_rq_no_longer_holds_is_restarted`.
- Recovery ran a job twice when several workers looked at once, and one-worker
  tests could not show it. Test anything that every worker does with several at
  the same time. Checked by `test_several_workers_restart_a_lost_job_once`.
- RQ lets a second attempt at a job overwrite the first one's status, so an
  indexed upload could end as failed. Read and write results only through
  `_record` and `_result` in `jobs/redis_queue.py`. Checked by
  `test_the_first_attempt_to_end_decides_the_result`.
- One broken entry in Redis stopped recovery for every job. Handle entries one at
  a time, and read jobs only through `_load`. Checked by
  `test_a_job_nobody_can_read_does_not_hold_up_the_others`.
- The crash test passed with no kills and with leaked files. A test that causes
  faults must fail when too few happened. Checked by `--min-kills` in
  `scripts/crash_test.py`.
- A script committed a merge with conflict markers in it. Checked by the "No
  conflict markers" step in CI.
- Two Postgres tests shared a collection name or assumed that nothing else takes
  versions, so they failed when tests ran in parallel. A test names its own
  collection, queue, and folder, and compares only with values it took itself.
  Checked by `-n 8` in CI's "Postgres and Redis tests" step.
