# Contextly highlights

A study guide to what Contextly is, what makes it good, and the measured
evidence behind each claim. Every number here comes from a committed file
in `results/`; the source is named next to it. Re-check this page after any
new benchmark run.

## 1. What it is, in one paragraph

Contextly is a production-grade retrieval-augmented generation (RAG) system
that answers questions from a document corpus with a citation for every
claim, and says **no** when the documents do not contain the answer. It is
measured on 147 Kubernetes documentation pages and a 160-question golden
benchmark, 32 of which are deliberately unanswerable. Every pipeline stage
is a swappable implementation behind a typed interface, every upgrade is
benchmarked before it is kept, and a pull request that lowers the numbers
fails CI.

## 2. Why it is a strong project

- **It is honest by construction.** Answers cite or decline. Citations are
  verified against the passages that were actually retrieved, never
  patched in after the fact.
- **It is measured, not claimed.** A verbatim-evidence golden set, standard
  IR metrics, a 14-step one-change-per-step ablation, and a CI gate that
  blocks regressions.
- **It reports negative results.** A score threshold for refusing did not
  generalize to held-out data; the docs say so and the design changed.
- **It covers the whole lifecycle:** ingestion, retrieval, reranking,
  generation, refusal, evaluation, an agent with memory, multi-tenant
  security, resilience, observability, Docker, and CI/CD.
- **It was audited.** Four independent review rounds found real defects
  (a permission bypass, metrics that could be gamed or inflated); each fix
  has a regression test.

## 3. Headline numbers

All on the 160-question benchmark, top-5 retrieval.

| What | Number | Source |
| --- | --- | --- |
| Retrieval recall@5, first rung → best stack | 40% → 90% | `results/RESULTS.md` (`01-fixed` → `12-parent-child`) |
| Hit@5 | 42% → 94% | same |
| MRR | 0.29 → 0.86 | same |
| Unanswerable questions declined, with Gemini | 32 / 32 | `production-gemini` row |
| False refusals (answerable questions refused), with Gemini | 7.8% | same |
| Near-miss questions declined (on topic, but not in the docs), offline → Gemini | 3 / 16 → 16 / 16 | `production` → `production-gemini` |
| Unanswerable questions that got an answer anyway | 13 → 0 of 32 | same, via `contextly diagnose` |
| Questions with no loss at any stage | 103 → 134 of 160 | same |
| Evidence found in the candidate pool, before the top-5 cut | 98% (all of it for 124 of 128) | per-item `candidate_recall` in `results/runs/production-gemini.json` |
| Citation support (cited passage really holds the evidence) | 48% → 81% | `production` → `production-gemini` |
| Answer token F1 | 0.20 → 0.54 | same |
| Replies accepted by the citation guard | 134 of 136 (7 after one re-ask) | per-item `guard` in `results/runs/production-gemini.json` |
| Score-threshold refusal on held-out data | 33% | `results/calibration.json` |
| Agent follow-up success, memory off → on | 27% → 45% (11 tasks) | `results/agent.json` |
| Tests | 187 | `uv run pytest --collect-only` |
| CI gate tolerance | fails on any metric drop > 0.02 | `.github/workflows/ci.yml`, `results/baseline.json` |

What moved retrieval the most (ladder rows): adding BM25 took recall@5 from
43% to 78%, BGE-small embeddings took it to 86%, and cross-encoder
reranking mainly improved ranking (MRR 0.70 → 0.81).

## 4. Feature tour

### Retrieval
- **Seven chunkers:** fixed, fixed-overlap, section-aware, recursive,
  semantic, parent-child, and agentic (propositions).
- **Three retrievers:** dense ANN, BM25, and hybrid reciprocal rank fusion
  (RRF, k = 60).
- **Three rerankers:** none, a heuristic blend, and an ms-marco
  cross-encoder (ONNX via fastembed).
- **Three embedders:** an offline hashing embedder, BGE-small (ONNX), and
  Gemini. A content-addressed SQLite cache keys vectors by provider, model,
  and width.
- **Metadata filters run inside the store** (Chroma `where`, Postgres
  `WHERE`), never as a Python loop afterward.
- **Small tenants still get full results.** HNSW alone applies a `WHERE`
  after collecting its neighbors, so a narrow tenant or ACL slice could come
  back short or empty. With pgvector 0.8 or later, filtered queries use
  iterative scans, which keep walking the graph until enough rows pass.
- **The BM25 cache can't serve deleted text.** Each cached index stores the
  store's revision, read before the scan, so a write from any process makes
  the next query rebuild it. The cache is LRU-bounded per filter.

### Answering: cite or decline
- Every answer carries structured citations (source, section path, chunk
  index, passage text).
- **Citation guard:** checks each model citation against the retrieved
  passages, re-asks the model once listing the problems, then falls back
  to a quote-only extractive answer. It never invents a citation.
- **Refusal:** one fixed sentence ("No. The indexed documents do not
  contain information about that.") with no citations. A rerank-score
  threshold refuses early; the model refuses whatever the context does not
  support.
- **Prompt-injection fencing:** retrieved text is wrapped in `<document>`
  tags and stripped of fence-breaking markup, including in headings.
- **Versioned prompts:** every answer records `name@version#fingerprint`.

### Evaluation
- A golden set of 160 Kubernetes questions with **verbatim evidence
  quotes**, checked in CI (`contextly golden-check`). Because labels are
  quotes, not chunk ids, the same questions score every chunker.
- Metrics: hit, recall, precision, MRR, nDCG at k; citation validity,
  support, and recall; answer F1; faithfulness; refusal accuracy split into
  out-of-scope and near-miss; false-refusal rate; error rate.
- Metrics are unconditional, so a system that refuses everything cannot
  score well.
- `bench` runs profiles in TTL sandboxes, checkpoints each profile, and
  records a ledger row. `gate` compares a PR against the baseline.
- `calibrate` chooses a refusal threshold on a dev split and reports it on
  held-out data.
- RAGAS (faithfulness, answer relevancy, context precision and recall)
  judged by Gemini, and a heuristic offline evaluator.

### Autopilot
- `diagnose` attributes every miss to the stage that lost it: retrieval,
  rerank, refusal, citation, or hallucination.
  On the Gemini run it changed the to-do list: of 26 lost questions, 15 lost
  evidence between the candidate pool and the top 5, and only 1 was never
  retrieved. 9 of those 15 are multi-hop.
- `optimize` searches 162 pipeline configurations with successive halving
  on a dev split and reports the winner and a Pareto frontier on held-out
  questions.
- `mine-logs` and `promote` turn production query logs into a review queue
  that grows the golden set.

### Research agent
- A LangGraph state machine: load memory, plan, research each
  sub-question through the cited RAG path, compose, save memory.
- Splits compound questions, resolves follow-ups to the section the last
  answer cited, and declines unanswerable parts by name.
- Durable SQLite memory per tenant; every run's steps are persisted.
- The agent eval runs follow-ups with memory on and off, so memory's value
  is measured, not assumed.

### Multi-tenant security
- Tenant and ACL predicates are applied inside the vector store query; the
  server overwrites any tenant a caller sends.
- API keys stored as SHA-256 digests, compared in constant time; read and
  write roles.
- A writer cannot grant an ACL outside their groups, delete documents they
  cannot read, or replace them by re-uploading the same filename (403).
- Per-key rate limits after authentication plus a per-IP bucket before it;
  streaming upload size cap.

### Resilience and cost control
- Per-request token and cost budgets, reserved before each model call.
- Retries with full jitter; a circuit breaker that counts only transient
  errors and allows one half-open trial.
- Every failure path degrades to a cited extractive answer or the refusal;
  the request never crashes.
- Per-(tenant, source) locks make concurrent re-ingest of one file safe.
- TTL sandboxes with a heartbeat for eval runs, swept when they expire.

### Observability
- Structured query audit log (opt-in) with each chunk's similarity score
  and whether it was used in the answer.
- Optional Langfuse trace per query, including the guard outcome.
- Freshness warnings for documents older than a configured age.
  They also flag cited passages that say a feature is deprecated or removed.

### Engineering and delivery
- Python 3.14, uv, FastAPI API, CLI, and a chat page.
- Chroma locally, PostgreSQL + pgvector (HNSW) in Docker Compose.
- GitHub Actions: ruff, mypy, pytest (187 tests), golden-set integrity,
  pgvector integration tests against a Postgres service, the quality gate
  with a PR comment, and a Docker build with a health-check smoke test.
- Every stage is a `Protocol` with a named registry, selected by one TOML
  profile (`contextly components` lists them).
- Four blameless incident write-ups in `docs/incidents/`.

### More that is built
- **Query rewriting:** off, heuristic, or Gemini; multi-query retrieval is
  one ladder rung.
- **File types:** PDF, DOCX, TXT, and Markdown ingestion through the CLI,
  the API, and the chat page's upload dialog.
- **Five versioned prompts:** `answer@v1`, `answer@v2` (fenced context and a
  retry template), `rewrite@v1`, `propositions@v1`, `plan@v1`. New behavior
  means a new version file, never an in-place edit.
- **Golden-set repairs are documented:** an audit's changes to 73 items are
  recorded one line each (id, what, why) in
  `evals/k8s/changes/2026-11-28-audit-repairs.md`.
- **Agent follow-up suite:** 14 two-turn conversations in
  `evals/k8s/agent_followups.jsonl`, plus generated compound and mixed tasks.
- **Non-root Docker image** (`USER contextly`) and Compose with pgvector.
  The public repository uses the [PolyForm Noncommercial License 1.0.0](../LICENSE).
- **Screenshots** of a cited answer and a refusal in `docs/images/`.

## 5. Stories worth telling (situation → action → result)

**Fabricated citations (INC-003, severity S1).** The original generator
stamped the top chunk's label on model sentences that cited nothing, so
hallucinations carried real-looking sources; it was caught in code review.
Built the citation guard: verify, re-ask once, fall back to quoting. On the
160-question Gemini run (`results/runs/production-gemini.json`, per-item
`guard`):

| Outcome | Replies |
| --- | --- |
| Accepted on the first try (cited answer or the model's own refusal) | 127 |
| Accepted after one citation re-ask | 7 |
| Fell back to direct quotes (citations still failed) | 1 |
| Degraded to quotes after model retries ran out | 1 |
| Refused by the score threshold before reaching the model | 24 |

Against the extractive generator, citation support rose from 48% to 81%, and 134 of the 136 replies that
reached the model were accepted. Two later fixes closed related gaps: a
heading containing `?` split a valid citation in two, and a NUL sequence in
an answer could fake the guard's citation mask.

**A refusal threshold that did not generalize.** A rerank-score threshold
chosen on dev data refused only 33% of unanswerable questions on held-out
data. Kept it as a cheap first filter and let the model's cite-or-decline
judgment handle the rest: 32 of 32 declined (19 by the threshold, 13 by the
model) at 7.8% false refusals.

**Retrieval from 40% to 90% recall@5.** Ran 14 rungs, one change each, from
fixed-size chunks with hashing embeddings to hybrid BM25 + BGE dense search,
cross-encoder reranking, and parent-child chunking. Lexical search was the
single biggest jump.

**A permission bypass found in review.** A writer could replace a document
their ACL hid from them by re-uploading the same filename. Added a
write-path ACL check that returns 403, with a regression test that failed
before the fix.

**Metrics that lied.** Reviews found: a quality score an always-refuse
system could beat; nDCG and precision inflated when fewer chunks came back;
and RAGAS failures (NaN) clamped to a perfect 1.0. Each was fixed with a
test, and the affected numbers were re-measured.

**Memory measured, not assumed.** The agent eval runs every follow-up
conversation twice, with memory and without. Memory lifted follow-up
success from 27% to 45%.

## 6. Design decisions and trade-offs

- **Evidence quotes over chunk ids** for gold labels, so changing the
  chunker does not invalidate the benchmark. Cost: relevance is a text-match
  rule (contiguous word runs) that had to be tuned and audited.
- **RRF for hybrid search** because it needs no score calibration between
  cosine similarity and BM25.
- **Filtering inside the store** so isolation cannot be forgotten by a
  caller and the vector search never returns rows a tenant may not see.
- **Offline-first.** Ingest, query, metrics, and the full test suite run
  with no API key, so CI is deterministic and free. Model numbers are a
  separate profile.
- **One embedder per collection,** enforced: opening an index with a
  different provider, model, or width raises instead of mixing vector
  spaces.
- **Degrade, don't fail.** Budget exhaustion, an open breaker, or exhausted
  retries return an extractive cited answer rather than an error.

## 7. Honest limits

- "Production-grade" means built and tested for production concerns; there
  is no real user traffic, so there are no latency-at-scale or uptime
  numbers.
- The Gemini numbers are one run; 32 unanswerable questions and 11
  follow-up tasks are small samples.
- Multi-hop is the weakest category: 4 of 16 come through with no loss,
  mostly because one of the passages needed drops out of the top 5.
- The 48% → 81% citation gain compares the extractive generator with Gemini
  behind the guard. It measures the two together, not the guard alone.
- With memory on, the agent wrongly answered 2 of 3 follow-ups it should have
  declined, against 1 of 3 with memory off. Memory helps follow-ups but can
  carry a topic too far.
- Offline (no LLM), the system refuses only 59% of unanswerable questions.
- The agent eval and RAGAS scores with Gemini, and a full optimizer run,
  are not yet recorded.
- The section chunker currently reads `#` comment lines inside fenced code
  blocks as headings, which garbles some citation paths.

## 8. Likely interview questions

- **What would you fix next?** Ranking for multi-hop questions. `diagnose`
  shows 98% of the evidence reaches the candidate pool, so better retrieval
  would add little; the top-5 cut loses 15 questions and retrieval loses 1.
- **Which change mattered most?** Adding BM25 (recall@5 43% → 78%), then BGE
  embeddings (86%). Reranking mainly improved ordering (MRR 0.70 → 0.81).
- **Why not just a score threshold for refusing?** It refused 33% of
  unanswerable questions on held-out data. The model's judgment over cited
  context closed the gap.
- **How do you know the citations are real?** Each citation must name a
  chunk retrieved for that question; anything else is removed and the
  model is re-asked once, then the answer falls back to direct quotes.
- **Why filter inside the vector store?** Post-filtering after the search
  can leave too few results and puts isolation in caller code; in-store
  filters make it impossible to skip.
- **How do you stop regressions?** CI re-runs an offline benchmark on every
  PR and fails on any metric drop above 0.02; changing the baseline needs a
  reason in the PR.
- **Is 27% → 45% significant?** No; it is an 11-task directional ablation,
  and it would need a larger set to claim more.

## 9. Metric glossary

- **Recall@5:** share of the gold evidence found in the top 5 chunks.
- **Hit@5:** share of questions with at least one relevant chunk in the
  top 5.
- **MRR:** average of 1 / rank of the first relevant chunk.
- **Citation support:** share of cited chunks that actually contain gold
  evidence.
- **Answer F1:** token overlap between the answer and the reference answer.
- **Refusal accuracy:** share of unanswerable questions declined.
- **False-refusal rate:** share of answerable questions wrongly declined.
- **Quality (project score):** mean of recall, MRR, citation support,
  answer F1, and refusal accuracy; use it for comparing profiles, not on a
  resume.
