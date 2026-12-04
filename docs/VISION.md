# Contextly: vision

Contextly is a production RAG system that answers from a document corpus
with a citation for every claim. When the corpus does not contain the
answer, it says no instead. Every quality claim it makes is backed by a
number from a reproducible evaluation, and a pull request that lowers that
number fails CI.

## Principles

1. **Ports first.** Every stage is a `Protocol` with a registry. An
   implementation is chosen by name in a pipeline profile, never by editing
   the caller. The simplest implementation ships first as the baseline.
2. **Measure every upgrade.** A new strategy is adopted only when the eval
   ledger shows it beats the current one on the golden set. Each step up the
   ladder is recorded with its numbers and commit.
3. **Cite or decline.** An answer cites retrieved chunks, and every
   citation is checked against the chunks that were actually retrieved.
   When support is missing, the reply is the refusal sentence. Nothing is
   inferred from outside knowledge.
4. **Fail loudly, degrade gracefully.** Every external call has a timeout, a
   retry budget, and a fallback. A request that exceeds its token or cost
   budget is stopped with a named error. Incidents are written up in
   `docs/incidents/`.
5. **Offline by default.** Ingest, retrieval, the deterministic metrics, and
   CI all run without an API key. LLM-judged metrics run when a key is
   present.
6. **Observable.** Each query logs the prompt version, every chunk returned,
   its similarity and rerank scores, whether the answer used it, per-stage
   latency, tokens, and cost.

## Pipeline

```
Loader → Chunker → Embedder → VectorIndex
                                   │
Query → QueryTransform → Retriever (dense | sparse | hybrid) → Reranker
      → Generator (prompt registry) → CitationGuard → Answer + citations
      → Tracer / QueryLog                    Evaluator ← golden set
```

Each arrow is a port. A *profile* (`profiles/*.toml`) names one
implementation per port, plus its parameters.

## Roadmap

| Phase | Scope | Status |
| --- | --- | --- |
| 0 | Foundation: lint/type/test gates, CI, docs | done |
| 1 | Stage ports, registries, TOML profiles, versioned prompts | done |
| 2 | Kubernetes docs corpus and golden set: answerable and unanswerable questions with verbatim evidence quotes | done |
| 3 | Eval harness: recall@k, precision@k, MRR, nDCG, citation validity, refusal accuracy, faithfulness, correctness. Ledger and baseline | done |
| 4 | Strategy ladder: chunkers × retrievers × rerankers × query transforms, every row recorded | done |
| 5 | Answer integrity: citation verification, re-ask then extractive fallback, refusal threshold, injection fencing | done |
| 6 | Failure handling: timeouts, retries, circuit breaker, fallback chain, budgets, rate limits, TTL eval sandboxes | done |
| 7 | Observability: structured query log, chunk usage tracking, Langfuse adapter | done |
| 8 | Tenant isolation, RBAC filters, stale document detection | done |
| 9 | CI quality gate: eval on every PR, fail on regression, metrics comment | done |
| 10 | Agent with memory: LangGraph, RAG as a tool, checkpointed state, agent eval | done |
| 11 | Docker and compose with pgvector | done |
| 13 | Autopilot: stage attribution, dev/test config search with Pareto frontier, production log mining into the golden set | done |
| 12 | Case study and results write-up: README results, Gemini benchmark, resume, screenshots | done (agent + RAGAS with Gemini pending, see HANDOFF) |
