# Contextly

[Source available for noncommercial use](#license)

Contextly retrieves passages from your documents, checks citations against
the retrieved text and declines questions when it finds insufficient support.
Each stage has a swappable implementation. CI compares the offline pipeline
against a recorded benchmark on every pull request.

- **Cite or decline.** Citations are verified against the chunks that were
  actually retrieved; an answer that fails is retried once and then replaced
  by a quote-only answer. A refusal uses one fixed sentence and no citations.
- **Benchmark coverage.** 320 questions across 147 Kubernetes and 64 FastAPI
  pages, including 80 deliberately unanswerable cases. CI verifies every
  evidence quote and checks that all 211 pages have coverage.
- **Production concerns built in.** Tenant isolation in the vector store
  filter, API keys, rate limits, per-request token and cost budgets, retries
  with jitter, a circuit breaker, TTL sandboxes for eval runs, structured JSON
  logs that carry a request ID and never contain user content, opt-in query
  audit logs (`QUERY_LOG_PATH`) with optional Langfuse traces, and a
  regression gate in CI.
- **Autopilot.** It says *where* each question is lost (retrieval, rerank,
  refusal, citation), can search 162 pipeline configurations with
  successive halving on a dev split and report the winner on held-out
  questions (built and tested; a full run is still to be recorded), and mines production query logs into a review queue that grows
  the golden set.
- **Agent with memory.** A LangGraph research agent that splits compound
  questions, resolves follow-ups from durable SQLite memory, and declines the
  parts the documents do not cover. Memory lifts follow-up success from 0.27
  to 0.45 in an ablation ([`results/agent.json`](results/agent.json)).

## Results

The Gemini pipeline found at least one supporting passage in the top five
for **230 of 240** answerable questions (95.8% Hit@5).
It declined **80 of 80** unanswerable questions, including all 45 near-misses.
It also declined **14 of 240** answerable questions (5.8%).

Across two independently indexed corpora, **Recall@5 rose from 41.5% to 94.0%** between the fixed-window hashing baseline and
BGE-small + BM25 with cross-encoder reranking and parent-child chunks.
This compares two complete retrieval pipelines on the same questions.
The hosted profile uses Gemini 3.5 Flash Lite with the citation guard.
The offline production profile uses extractive answers.

[Full results and reproduction steps](results/README.md) ·
[Kubernetes](results/RESULTS.md) · [FastAPI](results/fastapi/RESULTS.md) ·
[Combined metrics](results/combined.json)

| Cited answer | Refusal |
| --- | --- |
| ![A cited answer](docs/images/chat-cited-answer.png) | ![The refusal sentence](docs/images/chat-refusal.png) |

<!-- RESULTS:START -->

| Corpus | Profile | Hit@5 | Recall@5 | MRR@5 | Citation support | Answer F1 | Correct refusals | False refusals |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Kubernetes | Fixed | 68/160 | 40.9% | 0.297 | 27.1% | 0.147 | 29/40 | 60/160 |
| Kubernetes | Extractive | 151/160 | 91.6% | 0.864 | 49.1% | 0.199 | 26/40 | 21/160 |
| Kubernetes | Gemini | 151/160 | 91.6% | 0.864 | 84.0% | 0.524 | 40/40 | 10/160 |
| FastAPI | Fixed | 36/80 | 42.7% | 0.293 | 25.2% | 0.087 | 35/40 | 39/80 |
| FastAPI | Extractive | 79/80 | 98.8% | 0.951 | 49.2% | 0.140 | 36/40 | 15/80 |
| FastAPI | Gemini | 79/80 | 98.8% | 0.951 | 92.5% | 0.423 | 40/40 | 4/80 |
| Both | Fixed | 104/240 | 41.5% | 0.296 | 26.5% | 0.127 | 64/80 | 99/240 |
| Both | Extractive | 230/240 | 94.0% | 0.893 | 49.1% | 0.179 | 62/80 | 36/240 |
| Both | Gemini | 230/240 | 94.0% | 0.893 | 86.8% | 0.491 | 80/80 | 14/240 |

<!-- RESULTS:END -->

### Uploads under load

Uploads answer before the work is done, and queries stay more responsive while
it runs. The price is throughput. Same script, same laptop (4 cores, local
embeddings, `production` profile), 12 documents of about 18 KB from 4 uploaders:

| | Before (synchronous) | Now (Redis, 4 workers) |
| --- | --- | --- |
| Slowest upload reply | 35.6 s | 39 ms |
| Documents per minute, no queries | 12.3 | 10.4 |
| Query p95 while uploading | 5.8 s | 3.0 s |
| Documents per minute, with constant queries | 8.6 to 9.5 | 5.3 |

Embedding already used the whole CPU, so on one machine workers add safety and
faster replies, not speed. In a crash test with stand-in embeddings, 200 uploads
finished with no lost or mixed-up document while workers were killed at random.
Details and limits: [`results/ingest`](results/ingest/README.md).

## Architecture

```
                 ┌──────────── ingestion ────────────┐
files ─► loader ─► chunker ─► embedder ─► vector index (Chroma | pgvector, HNSW)
                    (7 strategies)  (hash | BGE | Gemini)   tenant_id · acl · section metadata
                                                                    │
question ─► planner (agent) ─► query rewrite ─► retriever ──────────┘
                                               (dense | BM25 | hybrid RRF; filters run in the store)
                                                     │
                                               reranker (none | hybrid | cross-encoder)
                                                     │
                                          abstention gate (score threshold)
                                                     │
                                generator (extractive | Gemini + versioned prompt)
                                                     │
                                citation guard ─► retry ─► extractive fallback
                                                     │
                          answer + citations + warnings + pipeline record + audit log
```

Every box is a `Protocol` with a registry (`contextly components` lists them).
A **profile** (`profiles/*.toml`) picks one implementation per stage:

```toml
name = "09-cross-encoder-k40"
embedding_provider = "fastembed"
chunker = "section"
retriever = "hybrid"
reranker = "cross-encoder"
candidate_k = 40
```

## Quick start

```bash
uv sync --extra local --extra agent                            # add --extra monitoring for RAGAS + Langfuse
uv run --no-sync contextly golden-check                         # Kubernetes
uv run --no-sync contextly golden-check --corpus evals/fastapi/corpus --golden evals/fastapi/golden.jsonl
uv run --no-sync contextly --profile profiles/production.toml ingest evals/k8s/corpus
uv run --no-sync contextly --profile profiles/production.toml query "What does a DaemonSet guarantee?"
uv run --no-sync contextly ask "What is a PodDisruptionBudget? How does it differ from a StatefulSet's maxUnavailable?"
uv run --no-sync contextly bench profiles/production.toml       # offline Kubernetes benchmark
uv run --no-sync contextly diagnose results/runs/production.json # where questions are lost
uv run --no-sync contextly optimize                                      # search configs, verify on held-out items
uv run --no-sync contextly mine-logs $QUERY_LOG_PATH                     # production gaps -> review queue
uv run --no-sync contextly serve                                         # HTTP API + chat page on :8000
```

Model-written answers: copy `.env.example` to `.env`, set `GEMINI_API_KEY`,
and use `--profile profiles/production-gemini-35-lite.toml`. Set `LANGFUSE_PUBLIC_KEY`
and `LANGFUSE_SECRET_KEY` to export a trace per query. Everything else runs
offline. `docker compose up` runs the API, two
ingest workers, Redis, and Postgres + pgvector. Uploads answer 202 at once and are indexed
in the background; `GET /jobs/{id}` reports the result.

After syncing extras, run commands with `uv run --no-sync`; a plain `uv run`
re-syncs and drops the extras.

## Engineering notes

- **Evidence-based relevance.** A matching passage must come from a labeled
  source and contain a contiguous run of the evidence words. Quotes up to
  eight words require a full match. Longer quotes require half, rounded up.
- **The citation fabrication bug** ([INC-003](docs/incidents/INC-003-fabricated-citations.md)).
  The original generator stamped the top chunk's label on uncited model
  sentences, giving hallucinations real-looking sources. Now: verify,
  re-ask once, fall back to quoting.
- **Refusal trade-off.** Both production profiles use a 0.725 score threshold
  selected on the [earlier Kubernetes set](results/archive/k8s-160/README.md).
  The offline pipeline declined 62/80 unsupported questions. Gemini with the
  citation guard declined 80/80. The full benchmark includes the original
  calibration questions.
- **Failures degrade, they do not crash.** Over-budget requests never reach
  the model; transient errors retry with jitter; a tripped breaker fails fast;
  every path ends in a cited extractive answer or the refusal.
- **Isolation lives in the index.** Tenant and ACL predicates run in the
  Chroma `where` / Postgres `WHERE` before the ANN probe, and the server
  overwrites any tenant a caller sends.

## Status and known limits

- Gemini with the guard failed to cite all the available evidence on
  9 questions where generation was the first stage to lose evidence.
  See [the stage breakdown](results/combined.json).
- The section chunker parses `#` comment lines inside fenced code blocks as
  headings, so some citation paths read like `* * * * *`. Fix and re-bench
  are queued.
- The agent eval and RAGAS scores with Gemini, and a full optimizer run, are
  not recorded yet.


Design record: [`docs/BLUEPRINT.md`](docs/BLUEPRINT.md) · Roadmap:
[`docs/VISION.md`](docs/VISION.md) · Incidents: [`docs/incidents/`](docs/incidents/)

## Checks

```bash
uv run --no-sync ruff check src tests scripts
uv run --no-sync mypy
uv run --no-sync pytest
uv run --no-sync contextly gate
```

CI runs lint, types, tests, golden-set integrity, the quality gate, and a
Docker build with a health-check smoke test on every pull request.

## License

Copyright © 2026 Rudraksh Gulati.

Contextly is available under the [PolyForm Noncommercial License 1.0.0](LICENSE).
You can study, run, modify, and share the code for noncommercial purposes
under the license terms. For commercial use, contact
[Rudraksh Gulati](https://github.com/eatncodee) for a separate license.

Versions already released under MIT retain their original terms.
See the [last MIT revision](https://github.com/eatncodee/Contextly/tree/8bb25c5479a615b373ce9db1f2e29e43aa8d0293).

The Kubernetes documentation corpus remains © The Kubernetes Authors,
licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
See [Kubernetes sources and changes](evals/k8s/SOURCE.md).
The [FastAPI documentation snapshot](evals/fastapi/SOURCE.md) remains
© Sebastián Ramírez under the [MIT license](evals/fastapi/LICENSE).
