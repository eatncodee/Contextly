# Contextly handoff: state, numbers, open work, and ideas

Updated 2026-12-04. Start here, then `docs/VISION.md` (roadmap) and
`docs/BLUEPRINT.md` (behavior). Agent rules: `AGENTS.md`.

## 1. Where the code is

Everything is on `main`. The user has authorized creating
and merging PRs on this project without asking; never force-push or delete
branches without asking. Merge with `gh pr merge N --merge`.

## 2. Open work, in order

1. **Section chunker treats `#` lines inside fenced code blocks as
   headings.** Example: `cron-jobs.md` gets the section path `* * * * *`,
   `secret.md` gets `NAME TYPE DATA AGE`. Fix the heading parser to skip
   fences (and strip `{#anchor}` suffixes), then re-run the ladder, since
   section paths feed chunk boundaries and citations.
2. **Gemini runs blocked by the free-tier quota** (500 requests per day per
   project). Still to record once quota allows (or billing is on):
   - `contextly --profile profiles/production-gemini.toml agent-eval --out results/agent-gemini.json`
     (a run on 2026-12-04 hit 189 quota errors and was discarded);
   - RAGAS on `evals/k8s/ragas_sample.json`: ingest `evals/k8s/corpus` with
     the `production-gemini` profile into a scratch `CHROMA_PATH`, then
     `contextly --profile profiles/production-gemini.toml eval evals/k8s/ragas_sample.json --evaluator ragas`.
     A 3-question check scored faithfulness 1.0 on all three.
3. **Offline refusal** stays weak (59% of unanswerable refused by
   `production`); with Gemini it is 100%. The agent's mixed tasks answer the
   unanswerable part 75% of the time offline.
4. `gate` does not check that the baseline's profile matches the profile
   being run.

## 3. Everything that exists

**Ports (all registry-backed; `contextly components`):**
- embedder: local-hash, fastembed BGE-small, gemini; the content-addressed
  cache keys on provider, model, and width
- chunker: fixed, fixed-overlap, section, recursive, semantic, parent-child,
  agentic
- retriever: dense, bm25 (revision-aware LRU cache), hybrid RRF
- query rewrite: off, heuristic, gemini
- reranker: none, hybrid heuristic, cross-encoder (ms-marco MiniLM)
- generator: extractive, gemini (citation guard, then retry, then
  extractive fallback)
- abstention: none, threshold
- agent planner: heuristic, gemini

**Profiles:** TOML files that overlay `Settings`; an unknown key is an error.
`profiles/baseline.toml`, `profiles/ladder/01..14`, and
`profiles/autopilot-base.toml`.

**Prompts:** versioned TOML: answer@v1, answer@v2 (fenced context and a retry
template), rewrite@v1, propositions@v1, plan@v1. Answers record
`name@version#fingerprint`.

**Safety and integrity:**
- citations are verified against retrieved chunks and never patched
  (INC-003);
- the prompt fence is stripped until stable;
- the fixed refusal sentence is used, and a refusal has no citations;
- freshness warnings for sources older than 365 days and for passages that
  mention deprecation.

**Failure handling:**
- per-request token and cost budget, reserved before each call;
- retries with full jitter, for transient errors only;
- circuit breaker that counts only transient errors, with one half-open
  trial;
- any model error degrades to an extractive answer;
- embed-before-delete ingest with per-file failure isolation;
- TTL sandboxes with a heartbeat and sweep;
- incidents INC-001 to INC-004 in `docs/incidents/`.

**Tenancy and security:**
- tenant and ACL predicates run in the Chroma `where` / pgvector `WHERE`,
  and a caller's principal overwrites any filters it sends;
- API keys are stored as SHA-256 and compared in constant time, with read
  and write roles;
- rate limiting after auth, per key, or per IP for failed and anonymous
  callers; buckets are LRU-bounded;
- an ASGI body limit that also handles chunked uploads;
- tenant-scoped, ACL-filtered listing; DELETE returns 404 when nothing
  matched; writers may only grant their own groups;
- pgvector iterative scans (≥ 0.8) for filtered queries;
- the CLI accepts `--tenant/--groups`.

**Observability:** an audit record per query with every chunk's rank,
similarity, signals, rerank score, `used_in_answer`, stage timings, tokens,
cost, prompt fingerprint, and request id. A Langfuse adapter is optional.

**Evaluation:**
- 147 Kubernetes pages and a 160-item golden set with verbatim evidence and
  alternatives (`golden-check` runs in CI);
- relevance uses contiguous runs (max(half, min(n, 8)) words);
- metrics: hit, recall, precision, MRR, and nDCG@k (each evidence item
  credited once), citation support and recall (unconditional),
  answered-only variants, answer F1, faithfulness, refusal accuracy (split
  out-of-scope / near-miss), false-refusal rate, error rate, latency;
- quality = mean(recall, MRR, citation_support, answer_f1, refusal_accuracy);
- the gate fails without a baseline, on a dataset change, or on a lost
  metric;
- `stable_split` assigns by a per-item hash;
- `calibrate` tunes on dev and reports test.

**Agent:**
- LangGraph `load_memory → plan → research loop → compose → save_memory`;
- the principal travels in run state;
- SQLite memory per tenant-owned thread, plus a run trace;
- follow-ups resolve to the section title the previous answer cited;
- step limit and token budget;
- `agent-eval` (compound tasks, mixed tasks that must decline by name,
  follow-ups scored on the final turn with memory on and ablated); 14
  follow-up conversations in `evals/k8s/agent_followups.jsonl`.

**Autopilot (moonshot, PR #13):**
- `diagnose`: stage attribution (retrieval, rerank, refused, unsupported,
  hallucinated, error), with advice;
- `optimize`: successive halving over 162 configs, stratified rung slices,
  shared indexes and models, Pareto frontiers (final rung and rung 0),
  held-out test score and generalization gap;
- `mine-logs`: a tenant-aware review queue in `.contextly/`;
- `promote`: reviewed entries become `P-*` golden items after validation,
  and private tenants need explicit opt-in.

**Deployment:** non-root Dockerfile; compose with pgvector. CI jobs: checks
(ruff, mypy, golden-check, pytest), quality-gate (with an embedding-DB cache
and a sticky PR comment), and a docker build with a smoke test.

## 4. Measured numbers

See `results/RESULTS.md` (ladder), `results/agent.json` (agent ablation),
`results/calibration.json` (abstention), `results/baseline.json` (CI gate).
`docs/RESUME.md` uses only these files.

## 5. Review history (what independent reviewers caught)

**Round 1, code and security:**
- the CI gate was a no-op;
- prompt-fence bypass with nested tags;
- deleted docs stayed answerable through the BM25 cache;
- non-transient model errors returned 500s and tripped a global breaker;
- the agent ran with another tenant's principal under concurrency;
- the rate limit could be bypassed by rotating keys;
- an unbounded BM25 cache;
- the embedding cache ignored model and width;
- blocking ingest;
- pgvector post-filtering;
- a chunked-upload bypass.

**Round 1, eval audit:**
- quality rewarded refusing (always-refuse beat BM25);
- errors left the denominators;
- the TTL sweep could delete a live sandbox;
- 3-gram relevance credited sibling sentences and other feature-state lines;
- inflated nDCG;
- calibration tuned on its own test items;
- soft agent-eval scoring;
- about 15 flawed golden items.

**Round 1, end-to-end:** almost everything passed. Gaps: missing
ci/production profiles, follow-up drift to the old topic, no CLI tenant flag,
listing ignored ACL, DELETE always returned 200.

**Round 2, Autopilot:**
- `diagnose` called old runs 100% ok;
- the split moved items as the set grew;
- unstratified rungs;
- the optimizer hard-coded retriever names;
- the profile path crashed outside the repo;
- mining dedup merged reversed questions;
- re-mining lost reviewer edits;
- promote crashed on bad entries;
- privacy of tenant questions.

All of the above are fixed with tests (commits `76ea407` … `9176f80`,
`96bad46`).

**Round 3, verifying the hardening fixes:**
- These hold: the BM25 cross-process cache (Chroma), non-transient error
  degradation, agent principal isolation, the chunked and keep-alive body
  limit, embedding-cache identity, sandbox heartbeat, golden repairs, and
  the calibrate split.
- New or remaining defects, listed in §2 step 2: pgvector connect, the
  concurrent re-ingest race, fence bypass through `cite`, bodies read before
  auth, ACL grant and delete gaps, split-quote relevance, the nDCG ideal,
  the agent-eval full-refusal label, and empty choices treated as transient.

## 7. How to work here (gotchas)

- **Run commands with `uv run --no-sync ...`.** Plain `uv run` re-syncs and
  drops the `local` and `agent` extras. Sync with
  `uv sync --extra local --extra agent`.
- **Do not switch branches or edit `src/` in a checkout where a bench is
  running.** Modules load lazily per index group. Use the worktree.
- `bench`, `gate`, `optimize`, and `agent-eval` use
  `.contextly/embeddings.db`. Cache keys changed in `32e3a76` (provider,
  model, and width), so the first run after that re-embeds once.
- Direct pushes to main are blocked by a local hook; land work through PRs.
- After a good checkpoint, spawn independent reviewers with only the code
  and the commit range, read-only and CPU-light. Fix confirmed findings with
  tests, then review again.
- Tests: `uv run --no-sync pytest` (about 183 tests; the local-model tests
  need the `local` extra and cached models).

## 8. Moonshot ideas (built: Autopilot; next candidates)

1. **Autopilot, closed loop:** a nightly job that mines logs, promotes
   reviewed items, re-runs `optimize`, and opens a PR with the new profile
   when the held-out gain beats a threshold and the gate passes.
2. **Learned abstention:** a small classifier on retrieval signals (top
   score, score gap, dense/BM25 agreement, cross-encoder logit) trained on
   golden dev, replacing the single threshold. This targets the near-miss
   refusal collapse in §4.
3. **Contextual retrieval:** model-written chunk preambles before embedding
   and BM25, measured on the ladder; also late chunking.
4. **Online feedback to reranker fine-tuning:** thumbs and citation clicks as
   labels; distil into the cross-encoder; A/B through profiles.
5. **Semantic answer cache:** keyed on query embedding plus tenant plus
   index revision, invalidated by the store revision counter that already
   exists.
6. **GraphRAG for multi-hop:** entity and section graph over the corpus,
   compared on the 16 multi-hop items where the agent and plain RAG are
   weakest.
7. **Cost-aware routing:** cheap path (BM25 + extractive) when confidence is
   high, the expensive path (cross-encoder + LLM) otherwise; Pareto by
   cost as well as latency.
8. **LLM-judge track:** a Gemini judge for answer correctness on top of
   token F1, calibrated against human labels on 30 items, run only when a
   key is present.
9. **pgvector scale track:** partitioned or partial HNSW per tenant, load
   test, and p95 under concurrency in compose.
10. **Streaming answers** with incremental citation verification.
