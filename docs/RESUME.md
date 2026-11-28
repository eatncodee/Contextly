# Resume: Contextly

Production-grade retrieval-augmented generation with verified citations,
measured end to end on a 160-question Kubernetes golden set.

## Headline numbers (all measured, `results/ledger.json`)

- 14-step strategy ladder, 160 golden questions, top-5, extractive
  generator, fully offline: quality 0.349 → **0.574**, recall@5
  0.402 → **0.902**, hit@5 0.422 → **0.938**, MRR 0.285 → **0.862**.
- Best stack: BGE-small embeddings + hybrid RRF retrieval +
  cross-encoder rerank + parent-child chunking.
- Calibrated abstention (threshold 0.725, chosen on dev, reported on
  held-out test): refusal accuracy 0.625 with false-refusal rate 0.094.
- CI runs lint, mypy, ~190 tests, golden-set integrity, a pgvector
  integration test, a quality-regression gate that comments on PRs,
  and a Docker smoke test — all green.

## What was built

- **Cite-or-decline answers.** Every answer carries citations verified
  against retrieved chunks; unsupported claims trigger a re-ask, then a
  quote-only extractive fallback, then the fixed refusal sentence.
  Prompt-injection fencing on context and citations.
- **Configurable pipeline.** 7 chunkers, 3 retrievers, 3 rerankers,
  3 embedders, pluggable generators, rewrite, and abstention — every
  stage swappable by TOML profile and registry name.
- **Evidence-based evaluation.** Verbatim-evidence golden set with
  alternatives, contiguous-run relevance, unconditional answer metrics
  that refusing cannot game, stage attribution, and TTL sandboxes.
  Independent audits caught and fixed 40+ defects, including a quality
  metric an always-refuse system could beat and a prompt-fence bypass.
- **Autopilot.** Stage attribution (`diagnose`), successive-halving
  search over 162 pipeline configs with dev/test splits and Pareto
  frontiers (`optimize`), and production-log mining into a reviewable
  golden-set queue (`mine-logs`, `promote`).
- **Tenancy and safety.** Tenant/ACL predicates enforced inside the
  vector store's `where`/`WHERE` before the ANN probe (Chroma and
  pgvector), API keys with roles, post-auth rate limits plus a pre-auth
  per-IP bucket, streaming upload caps, per-request token/cost budgets,
  jittered retries, a circuit breaker, and graceful degradation to
  extractive answers.
- **Research agent.** LangGraph agent with SQLite memory that splits
  compound questions, resolves follow-ups against cited sections, and
  declines unanswerable parts by name.
- **Operations.** Non-root Dockerfile, docker-compose with pgvector,
  embedding cache, CI quality gate with PR comments, and four blameless
  incident write-ups.

## Stack

Python 3.14, FastAPI, LangGraph, Chroma/pgvector, ONNX (fastembed BGE +
cross-encoder), uv, GitHub Actions.
