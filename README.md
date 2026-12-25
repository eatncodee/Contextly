# Contextly

[Source available for noncommercial use](#license)

A production RAG system that answers from a document corpus with a citation
for every claim, and says **no** when the documents do not contain the
answer. Every stage is a swappable implementation behind a port, every
upgrade is measured on a verified golden set, and a pull request that lowers
the numbers fails CI.

- **Cite or decline.** Citations are verified against the chunks that were
  actually retrieved; an answer that fails is retried once and then replaced
  by a quote-only answer. Unanswerable questions get one fixed refusal sentence.
- **Measured, not claimed.** 147 Kubernetes docs pages, 160 golden questions
  (32 deliberately unanswerable), evidence checked verbatim in CI.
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

Measured on `evals/k8s` (160 questions, 32 unanswerable, top-5). The ladder
rows (`01`–`14`) use the offline extractive generator, so they reproduce
without an API key; each changes one thing from the previous-numbered row
(the table is sorted by quality).
`production` is the best ladder stack plus a score threshold for refusing;
`production-gemini` is the same stack with Gemini (`gemini-2.5-flash`)
writing the answers through the citation guard. Full table:
[`results/RESULTS.md`](results/RESULTS.md).

**With Gemini writing answers, quality goes from 0.608 to 0.821.** All 32
unanswerable questions are declined (near-misses included) at a 7.8%
false-refusal rate, citation support rises from 0.48 to 0.81, and answer F1
from 0.20 to 0.54. Of 160 replies, 127 were accepted on the first try (cited
answers, or the model's own refusal), 7 after one citation re-ask, 1 fell
back to quoting, 1 degraded after retries, and 24 were refused by the score
threshold before generation (per-item `guard` in the run file).

| Cited answer | Refusal |
| --- | --- |
| ![A cited answer](docs/images/chat-cited-answer.png) | ![The refusal sentence](docs/images/chat-refusal.png) |

<!-- RESULTS:START -->

| Profile | Pipeline | Chunks | Quality | Hit@5 | Recall@5 | MRR | nDCG@5 | Cite support | Answer F1 | Refusal acc | Near-miss refusal | False refusal | Errors | p50 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `production-gemini` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · gemini | 4872 | 0.821 | 0.938 | 0.902 | 0.862 | 0.864 | 0.807 | 0.535 | 1.000 | 1.000 | 0.078 | 0.000 | 4143 |
| `production` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · extractive | 4872 | 0.608 | 0.938 | 0.902 | 0.862 | 0.864 | 0.479 | 0.201 | 0.594 | 0.188 | 0.133 | 0.000 | 1397 |
| `12-parent-child` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · extractive | 4872 | 0.574 | 0.938 | 0.902 | 0.862 | 0.864 | 0.491 | 0.207 | 0.406 | 0.062 | 0.102 | 0.000 | 1493 |
| `10-recursive` | fastembed/BAAI/bge-small-en-v1.5 · recursive · hybrid · cross-encoder · extractive | 2587 | 0.553 | 0.922 | 0.898 | 0.800 | 0.817 | 0.392 | 0.205 | 0.469 | 0.188 | 0.148 | 0.000 | 4180 |
| `09-cross-encoder-k40` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 3011 | 0.551 | 0.914 | 0.894 | 0.812 | 0.828 | 0.365 | 0.213 | 0.469 | 0.188 | 0.133 | 0.000 | 2220 |
| `08-cross-encoder` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 3011 | 0.549 | 0.914 | 0.891 | 0.814 | 0.826 | 0.359 | 0.210 | 0.469 | 0.188 | 0.141 | 0.000 | 1073 |
| `14-multi-query` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 3011 | 0.542 | 0.914 | 0.891 | 0.806 | 0.822 | 0.365 | 0.214 | 0.438 | 0.125 | 0.133 | 0.000 | 2916 |
| `13-section-small` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 4369 | 0.542 | 0.906 | 0.852 | 0.771 | 0.775 | 0.333 | 0.221 | 0.531 | 0.250 | 0.148 | 0.000 | 1917 |
| `11-semantic` | fastembed/BAAI/bge-small-en-v1.5 · semantic · hybrid · cross-encoder · extractive | 3417 | 0.537 | 0.930 | 0.880 | 0.766 | 0.786 | 0.361 | 0.209 | 0.469 | 0.188 | 0.141 | 0.000 | 2418 |
| `05-bge-dense` | fastembed/BAAI/bge-small-en-v1.5 · section · dense · none · extractive | 3011 | 0.528 | 0.883 | 0.863 | 0.690 | 0.735 | 0.398 | 0.221 | 0.469 | 0.125 | 0.195 | 0.000 | 17 |
| `07-heuristic-rerank` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · hybrid · extractive | 3011 | 0.509 | 0.852 | 0.828 | 0.692 | 0.726 | 0.370 | 0.215 | 0.438 | 0.125 | 0.133 | 0.000 | 42 |
| `06-bge-hybrid` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · none · extractive | 3011 | 0.508 | 0.859 | 0.836 | 0.699 | 0.737 | 0.355 | 0.212 | 0.438 | 0.125 | 0.133 | 0.000 | 32 |
| `04-bm25` | local-hash · section · bm25 · none · extractive | 3011 | 0.476 | 0.797 | 0.777 | 0.659 | 0.686 | 0.337 | 0.199 | 0.406 | 0.062 | 0.117 | 0.000 | 10 |
| `02-overlap` | local-hash · fixed-overlap · dense · none · extractive | 2225 | 0.357 | 0.461 | 0.427 | 0.312 | 0.333 | 0.251 | 0.139 | 0.656 | 0.375 | 0.367 | 0.000 | 5 |
| `03-section` | local-hash · section · dense · none · extractive | 3011 | 0.355 | 0.453 | 0.434 | 0.311 | 0.340 | 0.253 | 0.152 | 0.625 | 0.312 | 0.344 | 0.000 | 5 |
| `01-fixed` | local-hash · fixed · dense · none · extractive | 1915 | 0.349 | 0.422 | 0.402 | 0.285 | 0.319 | 0.259 | 0.143 | 0.656 | 0.438 | 0.367 | 0.000 | 5 |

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
uv run contextly golden-check                                  # verify the eval set
uv run contextly --profile profiles/production.toml ingest evals/k8s/corpus
uv run contextly --profile profiles/production.toml query "What does a DaemonSet guarantee?"
uv run contextly ask "What is a PodDisruptionBudget? How does it differ from a StatefulSet's maxUnavailable?"
uv run contextly bench profiles/ladder/*.toml                  # reproduce the results table
uv run contextly diagnose results/runs/09-cross-encoder-k40.json # where questions are lost
uv run contextly optimize                                      # search configs, verify on held-out items
uv run contextly mine-logs $QUERY_LOG_PATH                     # production gaps -> review queue
uv run contextly serve                                         # HTTP API + chat page on :8000
```

Model-written answers: copy `.env.example` to `.env`, set `GEMINI_API_KEY`,
and use `--profile profiles/production-gemini.toml`. Set `LANGFUSE_PUBLIC_KEY`
and `LANGFUSE_SECRET_KEY` to export a trace per query. Everything else runs
offline. `docker compose up` runs the API, two
ingest workers, Redis, and Postgres + pgvector. Uploads answer 202 at once and are indexed
in the background; `GET /jobs/{id}` reports the result.

After syncing extras, run commands with `uv run --no-sync`; a plain `uv run`
re-syncs and drops the extras.

## Engineering notes

- **Evidence-based relevance.** Gold labels are verbatim quotes, not chunk ids,
  so the same 160 questions score every chunker; a chunk is relevant when it
  holds half the quote's word 3-grams from the same source.
- **The citation fabrication bug** ([INC-003](docs/incidents/INC-003-fabricated-citations.md)).
  The original generator stamped the top chunk's label on uncited model
  sentences, giving hallucinations real-looking sources. Now: verify,
  re-ask once, fall back to quoting.
- **Refusal needs the model; a score threshold alone is not enough.**
  `contextly calibrate` replays a recorded run at every score threshold and
  picks the best balance on a dev split. That threshold does not hold up on
  the held-out split (refusal accuracy 0.33,
  [`results/calibration.json`](results/calibration.json)). Offline, the
  extractive generator refuses 59% of unanswerable questions; with Gemini
  reading the context behind the same threshold, it refuses all 32.
- **Failures degrade, they do not crash.** Over-budget requests never reach
  the model; transient errors retry with jitter; a tripped breaker fails fast;
  every path ends in a cited extractive answer or the refusal.
- **Isolation lives in the index.** Tenant and ACL predicates run in the
  Chroma `where` / Postgres `WHERE` before the ANN probe, and the server
  overwrites any tenant a caller sends.

## Status and known limits

- Offline, the extractive generator refuses only 59% of unanswerable
  questions; Gemini closes that gap (see Results).
- The section chunker parses `#` comment lines inside fenced code blocks as
  headings, so some citation paths read like `* * * * *`. Fix and re-bench
  are queued.
- The agent eval and RAGAS scores with Gemini, and a full optimizer run, are
  not recorded yet.


Design record: [`docs/BLUEPRINT.md`](docs/BLUEPRINT.md) · Roadmap:
[`docs/VISION.md`](docs/VISION.md) · Incidents: [`docs/incidents/`](docs/incidents/)

## Checks

```bash
uv run ruff check src tests scripts
uv run mypy
uv run pytest
uv run contextly gate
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
See [corpus sources and changes](evals/k8s/SOURCE.md).
