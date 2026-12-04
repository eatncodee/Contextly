# Resume: Contextly

Production-grade retrieval-augmented generation with verified citations,
measured end to end on a 160-question Kubernetes golden set.

## Headline numbers (all measured, `results/ledger.json`)

- 14-step strategy ladder, 160 golden questions, top-5, extractive
  generator, fully offline: quality 0.349 → **0.574**, recall@5
  0.402 → **0.902**, hit@5 0.422 → **0.938**, MRR 0.285 → **0.862**.
- Best stack: BGE-small embeddings + hybrid RRF retrieval +
  cross-encoder rerank + parent-child chunking.
- Same stack with Gemini answers behind a citation guard: quality
  **0.821**, all 32 unanswerable questions declined at a 7.8%
  false-refusal rate, citation support 0.48 → **0.81**, answer F1
  0.20 → 0.54; 134 of 136 model replies were accepted by the
  citation guard (7 after one re-ask), 2 fell back to quoting.
- Research agent (`results/agent.json`, production profile, 42 tasks):
  conversation memory lifts follow-up success from 0.27 to **0.45**;
  compound-question success 0.55 with no hallucinated parts.
- CI runs lint, mypy, ~180 tests, golden-set integrity, a pgvector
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
  Independent review rounds caught and fixed defects including a quality
  metric an always-refuse system could beat, a prompt-fence bypass, and an
  ACL bypass on re-ingest.
- **Autopilot.** Stage attribution (`diagnose`), a successive-halving
  optimizer over a 162-config space with dev/test splits and Pareto
  frontiers (`optimize`; built and unit-tested, not yet run on the full
  set), and production-log mining into a reviewable
  golden-set queue (`mine-logs`, `promote`).
- **Tenancy and safety.** Tenant/ACL predicates enforced inside the
  vector store's `where`/`WHERE` before the ANN probe (Chroma and
  pgvector), API keys with roles, post-auth rate limits plus a pre-auth
  per-IP bucket, streaming upload caps, per-request token/cost budgets,
  jittered retries, a circuit breaker, and graceful degradation to
  extractive answers.
- **Research agent.** LangGraph agent with SQLite memory that splits
  compound questions, resolves follow-ups against cited sections, and
  declines unanswerable parts by name. Memory's value is measured by an
  ablation, not assumed.
- **Operations.** Non-root Dockerfile, docker-compose with pgvector,
  embedding cache, CI quality gate with PR comments, and four blameless
  incident write-ups.

## Stack

Python 3.14, FastAPI, LangGraph, Chroma/pgvector, ONNX (fastembed BGE +
cross-encoder), Gemini, RAGAS, Langfuse, uv, GitHub Actions.

## Known limits (measured)

- Offline (no LLM), refusing unanswerable questions is the weakest
  stage: 59% refused with the threshold, and a rerank-score threshold
  chosen on dev (0.725) did not generalize: held-out refusal accuracy
  0.33 on 6 unanswerable items (`results/calibration.json`).
- Mixed answerable + unanswerable agent tasks still answer the
  unanswerable part 75% of the time (`results/agent.json`).
- The LLM numbers are one run on 160 questions (32 unanswerable); the
  agent and RAGAS evaluations with Gemini are not yet recorded.
