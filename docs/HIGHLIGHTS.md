# Contextly highlights

A study guide to what Contextly is, what makes it good, and the measured
evidence behind each claim. Every number here comes from a committed file
in `results/`; the source is named next to it. Re-check this page after any
new benchmark run.

## 1. What it is, in one paragraph

Contextly is a production-grade retrieval-augmented generation (RAG) system
that answers questions from a document corpus with a citation for every
claim, and says **no** when the documents do not contain the answer. It is
measured on 320 questions across 147 Kubernetes pages and 64 FastAPI
pages. The two indexes are evaluated separately and the individual results
are pooled. CI validates both datasets and gates Kubernetes quality.

## 2. Why it is a strong project

- **It is honest by construction.** Answers cite or decline. Citations are
  verified against the passages that were actually retrieved, never
  patched in after the fact.
- **It is measured, not claimed.** A verbatim-evidence golden set, standard
  IR metrics, ten profiles scored on both corpora and a CI gate that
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

On 320 questions across two independently indexed corpora, Contextly found
supporting evidence in the top five for **230 of 240** answerable questions.
It declined **all 80** unsupported questions, including 45 near-misses.

The baseline uses fixed windows, local hashing, dense retrieval and extractive
answers. Production uses parent-child chunks, BGE-small + BM25, cross-encoder
reranking and a citation-checked hosted generator. Both ran on the same questions.
The offline production profile achieved the same retrieval scores.

| Metric | Fixed windows | Production with hosted answers |
| --- | ---: | ---: |
| Recall@5 | 41.53% | **93.96%** |
| Hit@5 | 43.33% | **95.83%** |
| MRR@5 | 0.296 | **0.893** |
| Citation support | 26.46% | **86.81%** |
| Correct refusals | 64/80 | **80/80** |
| False refusal rate | 41.25% | **5.83%** |

On the 159 unchanged Kubernetes questions, retrieval scores held steady
and citation support rose from 80.73% to 81.90%. See the
[question analysis](../results/README.md#question-analysis) for the matched
scores and the breakdown of refusals by evidence availability.

Source data and scoring rules are in the [benchmark report](../results/README.md).
The [combined metrics](../results/combined.json) include the stage counts.
The original [14-profile ladder](../results/archive/k8s-160/RESULTS.md)
uses the smaller Kubernetes dataset.

On the 240 answerable questions, MRR@5 rose from 0.296 to 0.893
and mean evidence recall rose from 41.5% to 94.0%.
The Gemini pipeline found all required evidence in the candidate pool for
236 questions and in the final results for 221.
The [agent memory ablation](../results/agent.json) measured 3/11 successful
follow-ups without memory and 5/11 with memory on a separate task set.

### Query latency and scale

Across 200 Kubernetes queries, the offline production pipeline retrieved
40 candidates in a median **55 ms**. Including cross-encoder reranking and
an extractive answer or refusal, median latency was **1.68 s** and p95 was
**2.25 s**.

A separate test indexed **100,000 synthetic, single-chunk documents** with
local hashing on a four-core CPU. With one client, dense retrieval took
**12.94 ms** at the median and **15.29 ms** at p95. With four clients,
throughput reached **90.6 dense searches/s** or **2.7 hybrid searches/s**.
These figures cover candidate retrieval only.

[Latency percentiles, indexing speed, memory and raw samples](../results/performance/README.md)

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
- Two golden sets contain 240 answerable items with verbatim evidence and
  80 refusal cases. Evidence quotes stay valid across different chunkers.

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
  On the Gemini run, 1 questions had no candidate evidence and
  17 lost evidence between candidate retrieval and the top five.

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
- GitHub Actions: ruff, mypy, pytest (377 tests at this benchmark revision), golden-set integrity,
  pgvector integration tests against a Postgres service, the quality gate
  with a PR comment, and a Docker build with a health-check smoke test.
- Every stage is a `Protocol` with a named registry, selected by one TOML
  profile (`contextly components` lists them).
- Six incident write-ups in `docs/incidents/`.

### More that is built
- **Query rewriting:** off, heuristic, or Gemini; multi-query retrieval is
  one ladder rung.
- **File types:** PDF, DOCX, TXT, and Markdown ingestion through the CLI,
  the API, and the chat page's upload dialog.
- **Five versioned prompts:** `answer@v1`, `answer@v2` (fenced context and a
  retry template), `rewrite@v1`, `propositions@v1`, `plan@v1`. New behavior
  means a new version file, never an in-place edit.
- **Golden-set repairs are documented:** the original audit's edits are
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
The citation guard verifies each citation and retries once before falling
back to quotes. The two Gemini runs produced these outcomes.

| Citation guard outcome | Kubernetes | FastAPI | Total |
| --- | ---: | ---: | ---: |
| Declined before generation | 31 | 33 | 64 |
| Accepted first response, including refusals | 160 | 79 | 239 |
| Accepted after a citation retry | 8 | 8 | 16 |
| Fell back to extractive after citation checks | 1 | 0 | 1 |

Citation support rose from 49.1% for extractive answers to
86.8% with Gemini and the guard. The comparison includes both
the generator and its validation logic.

**Abstention.** The [original threshold calibration](../results/archive/k8s-160/calibration.json) declined 33% of
unanswerables on its held-out split. The expanded benchmark keeps the same
0.725 threshold. The offline profile declined 27 of 45 near-misses,
compared with 45 for Gemini with the guard. Both metrics include
questions from the earlier calibration set.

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
- The Gemini results represent one run on each corpus. The questions were
  authored from the documents and may share vocabulary with them.
- On questions labeled multi-hop, 10 of 25 had no measured stage loss.
  This diagnostic checks evidence coverage. A human might still disagree
  with the answer.
- With memory on, the agent wrongly answered 2 of 3 follow-ups it should have
  declined, against 1 of 3 with memory off. Memory helps follow-ups but can
  carry a topic too far.
- Offline (no LLM), the system refuses 62 of 80 unanswerable questions.
- The agent eval and RAGAS scores with Gemini, and a full optimizer run,
  are not yet recorded.
- The section chunker currently reads `#` comment lines inside fenced code
  blocks as headings, which garbles some citation paths.

## 8. Likely interview questions

- **What would you fix next?** Look at the 17 queries that lost evidence
  between the candidate pool and the final results. Multi-hop questions
  need several passages to survive that cut.
- **Which retrieval systems did you compare?** The fixed-window hashing
  baseline reached 41.5% Recall@5 and the production stack reached
  94.0% on the same 240 answerable questions.
- **What is the cost of refusing?** Gemini with the guard declined
  14 answerable questions out of 240. Report this with refusal accuracy.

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
- **Citation support:** per-question share of citations matching gold
  evidence, averaged over answerable questions with refusals scoring zero.
- **Answer F1:** token overlap between the answer and the reference answer.
- **Refusal accuracy:** share of unanswerable questions declined.
- **False-refusal rate:** share of answerable questions wrongly declined.
- **Quality (project score):** mean of recall, MRR, citation support,
  answer F1, and refusal accuracy; use it for comparing profiles, not on a
  resume.
