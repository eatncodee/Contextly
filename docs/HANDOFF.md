# Contextly handoff: state, numbers, open work, and ideas

Snapshot written 2026-11-28 so the work can resume with no chat history.
Start here, then `docs/VISION.md` (roadmap) and `docs/BLUEPRINT.md`
(behavior). Agent rules: `AGENTS.md`.

## 1. Where the code is

| Branch | State | PR |
| --- | --- | --- |
| `main` | Phases 0–4 merged (#9, #10, #11) | – |
| `feature/production-hardening` | Phases 5–11 plus all review fixes; head `7978f2c` | #12 → main, open |
| `feature/autopilot` | Autopilot (diagnose, optimize, mine-logs, promote) plus its review fixes; head `96bad46` | #13 → `feature/production-hardening`, open (stacked) |

Checkouts:
- `/home/rudraksh-gulati/Projects/Contextly`: on `feature/production-hardening`.
- `/home/rudraksh-gulati/Projects/Contextly-autopilot`: a git worktree on
  `feature/autopilot`. Run its checks with the main venv and
  `PYTHONPATH=<worktree>/src`.

Merge order: #12 then #13. If #12 merges first, retarget #13 to `main` with the
REST API: `gh api -X PATCH repos/eatncodee/Contextly/pulls/13 -f base=main`.
`gh pr edit` fails on a deprecated GraphQL field. Merge with merge commits;
the repo convention is `gh pr merge N --merge`, and branches are kept.

The user has authorized creating and merging PRs on this project without
asking. Never force-push or delete branches without asking.

## 2. Open work, in order

1. **Finish the strategy ladder.** The run of
   `contextly bench profiles/ladder/*.toml` started at commit `9176f80`. Rows
   01–07 are recorded in `results/ledger.json` (untracked; copy in `docs/snapshots/ledger-2026-11-28-partial.json`, table in §4).
   Rows 08–14 (cross-encoder, k40, recursive, semantic, parent-child,
   section-small, multi-query) remain. Resume with
   `uv run --no-sync contextly bench --resume profiles/ladder/*.toml` from the
   main checkout. Per-profile checkpoints mean nothing recorded is lost.
2. **Fix the round-3 review findings.** These are confirmed by repros, which
   live in the session scratchpad and may be gone; re-derive them from the
   descriptions. Fix in this order, each with a regression test, on
   `feature/production-hardening`:
   1. **pgvector cannot connect.** `pgvector.py` `_connect` runs
      `SELECT extversion` before setting `autocommit = True`, and psycopg
      refuses because a transaction is open. Fix: pass `autocommit=True` to
      `psycopg.connect`, or set it before any query. There is no pgvector
      test or CI job; add one (testcontainers, or a compose service in CI).
   2. **Concurrent re-ingest of one file keeps both versions.** Ingest now
      runs in a threadpool, so delete/delete/upsert/upsert interleave and
      both versions survive, because chunk ids include a content hash. Fix:
      a per-(tenant, source) lock around delete+upsert in
      `ProductionRAG.ingest` / `ingest_path`.
   3. **Fence bypass through a heading.** `format_context` copies
      `chunk.citation` (including `section_path`) into `cite="..."` and only
      replaces quotes. A heading containing `</document>` closes the fence.
      Fix: apply the fence strip to the citation and escape `<`, `>`, and `"`.
   4. **Bodies are read before auth and the rate limit.** The limiter moved
      into a FastAPI dependency, so multipart bodies are parsed first: 6
      bad-key 1.5 MB uploads pulled 9 MB. Fix: keep a cheap per-IP bucket in
      the `guard` middleware before `call_next`, as well as the per-key
      limit after auth.
   5. **ACL gaps.**
      - A writer with no groups can grant any ACL; the check skips when
        `caller.groups` is empty. Fix: require the ACL to be a subset of
        `{*} ∪ groups` always.
      - DELETE ignores ACLs, and the 404/200 split is an existence oracle.
        Fix: scope `delete_source` by the caller's groups (delete only
        chunks the caller can read), and return 404 when nothing visible
        matched.
   6. **The relevance rule misses split quotes.** `required_run` demands 8
      contiguous words for any 9–15-word quote, so a 6/6 or 7/5 split
      credits neither chunk. 87 of 173 golden quotes are 9–15 words. Fix:
      `required_run(n) = n if n <= 8 else ceil(0.5 * n)`, and fix the
      docstring.
   7. **nDCG cannot reach 1.0 for multi-evidence items.** The ideal assumes
      every evidence item at rank 1, so a perfect 2-evidence ranking scores
      0.815; 43 items have more than one quote. Fix: IDCG = sum of
      1/log2(r+1) for r in 1..min(k, len(evidence)), with DCG still
      crediting each evidence item once at its first rank.
   8. **The agent eval labels a full refusal of a mixed task as a
      hallucination.** A bare refusal fails `declined_by_name`. Fix: when
      the reply is a whole refusal, count the unanswerable part as declined
      correctly; the answerable part already scores 0 recall.
   9. **The empty-`choices` reply is treated as transient.** Three empty
      responses open the breaker for every tenant. Fix: raise a non-transient
      error, so the generator degrades without counting it toward the
      breaker.

   Lower severity:
   - A `BaseException` during the half-open trial leaves
     `_trial_in_flight=True` forever; reset it in `finally`.
   - Follow-up `_topic` loses the subject after a declined turn and leaks the
     pronoun. Fall back to the last *cited* assistant turn and drop anaphora
     words from the fallback.
   - pgvector `reset()` bumps the revision before `DROP` in autocommit
     (possible stale cache); bump after.
   - `relaxed_order` rows should be re-sorted by distance in Python.
   - The `SparseRetriever` LRU is mutated without a lock while ingest threads
     call `invalidate`; add a lock.

   After fixing, run a fresh independent review of the fix commits before
   merging #12 (see §7).
3. **CI gate inputs, which #12 needs before its quality-gate job can pass:**
   - choose `profiles/ci.toml` from the ladder, the best stack CI can run in
     about 30 minutes (BGE + cross-encoder, candidate_k 20 or 40);
   - write `profiles/production.toml`, which the README and `compose.yaml`
     reference: the best ladder or optimizer profile plus
     `abstention = "threshold"` with the calibrated threshold;
   - run `contextly gate --update-baseline` and commit
     `results/baseline.json`;
   - commit `results/ledger.json` and `results/RESULTS.md`, keeping
     `results/runs/` ignored.
4. **Calibrate abstention:** `contextly calibrate results/runs/<best>.json`
   chooses a threshold on dev and reports test. Near-miss refusal is weak
   (0.06–0.44 in the ladder), so this is the biggest quality lever left.
5. **Run Autopilot for real:** `contextly optimize` (or `--quick` first);
   commit `results/optimize.json` and `profiles/optimized.toml`.
6. **Agent eval:** `contextly agent-eval`, which reports memory on vs
   ablated on follow-ups. Commit `results/agent.json`.
7. Fill the README results table (`<!-- RESULTS:START -->` markers) from
   `results/RESULTS.md`, then merge #12 and #13.
8. **Resume** (`docs/RESUME.md`): bullets that use only measured numbers
   from the ledger, the optimizer, and agent eval. Section 6 has the draft.
9. After each checkpoint, run fresh independent reviewers (see §7).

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

## 4. Measured so far (ladder re-run, corrected metrics, commit `9176f80`)

160 questions, top-5, extractive generator, offline.

| Profile | Chunks | Quality | Hit@5 | Recall@5 | MRR | nDCG@5 | Cite support | Answer F1 | Refusal acc | Near-miss refusal | False refusal | p50 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 01-fixed (hash, 800/0, dense, no rerank) | 1915 | 0.346 | 0.414 | 0.391 | 0.282 | 0.295 | 0.259 | 0.142 | 0.656 | 0.438 | 0.375 | 11 |
| 02-overlap | 2225 | 0.359 | 0.461 | 0.431 | 0.310 | 0.321 | 0.255 | 0.141 | 0.656 | 0.375 | 0.367 | 11 |
| 03-section | 3011 | 0.351 | 0.438 | 0.422 | 0.308 | 0.325 | 0.250 | 0.151 | 0.625 | 0.313 | 0.344 | 10 |
| 04-bm25 | 3011 | 0.475 | 0.797 | 0.777 | 0.659 | 0.667 | 0.335 | 0.199 | 0.406 | 0.063 | 0.117 | 22 |
| 05-bge-dense | 3011 | **0.529** | 0.883 | 0.863 | 0.690 | 0.708 | 0.398 | 0.223 | 0.469 | 0.125 | 0.188 | 30 |
| 06-bge-hybrid (RRF) | 3011 | 0.508 | 0.859 | 0.836 | 0.699 | 0.709 | 0.356 | 0.212 | 0.438 | 0.125 | 0.133 | 59 |
| 07-heuristic-rerank | 3011 | 0.511 | 0.859 | 0.836 | 0.695 | 0.708 | 0.370 | 0.215 | 0.438 | 0.125 | 0.133 | 89 |

Read-outs so far:
- Recall@5 rose from 0.39 to 0.86 (2.2×) from the baseline to BGE.
- Hybrid RRF did *not* beat strong dense embeddings here.
- As retrieval improves, refusal of unanswerable near-misses collapses
  (0.44 → 0.06–0.13), because better retrieval always finds something
  plausible. That is the case for calibrated abstention (open work, step 4).

Superseded run (old metrics, before the audit; for context only): baseline
0.353, BM25 0.472, BGE 0.521, cross-encoder 0.547, cross-encoder k40 0.549,
recursive 0.551, multi-query 0.541.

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

## 6. Resume draft (replace placeholders only with measured numbers)

**Contextly: production RAG with measured quality** (Python, LangGraph,
Chroma/pgvector, FastAPI, ONNX)
- Built a RAG system that cites every claim or declines. Citations are
  verified against what was retrieved, with re-ask and quote-only fallback.
  Context is fenced against prompt injection.
- Made every stage (7 chunkers, 3 retrievers, 3 rerankers, 3 embedders,
  generators, abstention) swappable by config, and measured a 14-step
  strategy ladder on a 160-question Kubernetes golden set with verbatim
  evidence: recall@5 from 0.39 to 0.86 and quality from 0.35 to
  [final best].
- Designed an evidence-based eval harness: contiguous-run relevance,
  unconditional answer metrics that refusing cannot game, stage attribution,
  and TTL sandboxes. Independent audits found and fixed 30+ defects,
  including a quality metric an always-refuse system could beat.
- Built Autopilot: a successive-halving search over 162 pipeline configs on a
  stable dev split, with a quality/latency Pareto frontier and held-out test
  validation ([dev] vs [test], gap [x]). Production query logs are mined into
  a review queue that grows the golden set.
- Enforced tenant and ACL isolation inside the vector-store filter, with API
  keys and roles, post-auth rate limits, streaming upload caps, per-request
  token and cost budgets, retries with jitter, a circuit breaker, and
  graceful degradation.
- Shipped a LangGraph research agent with SQLite memory that splits compound
  questions and declines the unanswerable parts by name; memory raises
  follow-up evidence recall from [x] to [y].
- CI gate: lint, types, 180+ tests, golden-set integrity, a quality
  regression gate that comments on PRs, and a Docker build with a smoke test.
  Four blameless incident write-ups.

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
- Tests: `uv run --no-sync pytest` (about 180 tests; the local-model tests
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
