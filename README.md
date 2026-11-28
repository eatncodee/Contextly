# Contextly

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
  with jitter, a circuit breaker, TTL sandboxes for eval runs, structured
  query audit logs, and a regression gate in CI.
- **Autopilot.** It says *where* each question is lost (retrieval, rerank,
  refusal, citation), searches 162 pipeline configurations with successive
  halving on a dev split and reports the winner on held-out questions, and
  mines production query logs into a review queue that grows the golden set.
- **Agent with memory.** A LangGraph research agent that splits compound
  questions, resolves follow-ups from durable SQLite memory, and declines the
  parts the documents do not cover.

## Results

Measured on `evals/k8s` (160 questions, top-5, offline extractive generator
so numbers are reproducible without an API key). Each row changes one thing
from the row above. Full table: [`results/RESULTS.md`](results/RESULTS.md).

<!-- RESULTS:START -->
<!-- RESULTS:END -->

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
uv sync --extra local --extra agent
uv run contextly golden-check                                  # verify the eval set
uv run contextly --profile profiles/production.toml ingest evals/k8s/corpus
uv run contextly --profile profiles/production.toml query "What does a DaemonSet guarantee?"
uv run contextly ask "What is a PodDisruptionBudget? How does it differ from a StatefulSet's maxUnavailable?"
uv run contextly bench profiles/ladder/*.toml                  # reproduce the results table
uv run contextly diagnose results/runs/09-cross-encoder-k40.json # where questions are lost
uv run contextly optimize                                      # search configs, verify on held-out items
uv run contextly mine-logs logs/queries.jsonl                  # production gaps -> review queue
uv run contextly serve                                         # HTTP API + chat page on :8000
```

Set `GEMINI_API_KEY` for model-written answers; everything else runs offline.
`docker compose up` runs the API against Postgres + pgvector.

## Engineering notes

- **Evidence-based relevance.** Gold labels are verbatim quotes, not chunk ids,
  so the same 160 questions score every chunker; a chunk is relevant when it
  holds half the quote's word 3-grams from the same source.
- **The citation fabrication bug** ([INC-003](docs/incidents/INC-003-fabricated-citations.md)).
  The original generator stamped the top chunk's label on uncited model
  sentences, giving hallucinations real-looking sources. Now: verify,
  re-ask once, fall back to quoting.
- **Abstention is calibrated, not guessed.** `contextly calibrate` replays a
  recorded run at every score threshold and picks the best balance between
  refusing unanswerable and answering answerable questions.
- **Failures degrade, they do not crash.** Over-budget requests never reach
  the model; transient errors retry with jitter; a tripped breaker fails fast;
  every path ends in a cited extractive answer or the refusal.
- **Isolation lives in the index.** Tenant and ACL predicates run in the
  Chroma `where` / Postgres `WHERE` before the ANN probe, and the server
  overwrites any tenant a caller sends.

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

Corpus: Kubernetes documentation, © The Kubernetes Authors, CC BY 4.0
(see [`evals/k8s/SOURCE.md`](evals/k8s/SOURCE.md)).
