# Contextly benchmark

The Gemini pipeline found at least one supporting passage in the top five
for **230 of 240** answerable questions (95.8% Hit@5).
It declined **80 of 80** unanswerable questions, including
45 of 45 near-misses. It also declined **14 of 240**
answerable questions (5.8%).

## Baseline and production

| Metric | Fixed windows | Production with hosted answers |
| --- | ---: | ---: |
| Recall@5 | 41.53% | **93.96%** |
| Hit@5 | 43.33% | **95.83%** |
| MRR@5 | 0.296 | **0.893** |
| Citation support | 26.46% | **86.81%** |
| Correct refusals | 64/80 | **80/80** |
| False refusal rate | 41.25% | **5.83%** |

These scores compare the fixed baseline and the hosted production pipeline
on the same 320 questions. Ten profiles across two corpora produced 3,200
question results. The [combined metrics](combined.json) include every profile.

## Dataset and scoring

| Independent index | Pages | Answerable | Near-miss | Out of scope | Total |
| --- | ---: | ---: | ---: | ---: | ---: |
| [Kubernetes](../evals/k8s/README.md) | 147 | 160 | 21 | 19 | 200 |
| [FastAPI](../evals/fastapi/README.md) | 64 | 80 | 24 | 16 | 120 |
| Combined | 211 | 240 | 45 | 35 | 320 |

The questions are authored benchmark cases. Every page has primary evidence.
Each run searches only its own corpus. The combined scores pool the individual
question records. The [combined report](combined.json) includes counts by
stage and corpus, full metrics and both dataset fingerprints.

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

Fixed uses 800-character windows, local hashing and dense retrieval.
Extractive and Gemini use BGE-small, BM25 and dense retrieval fused with
reciprocal rank fusion, cross-encoder reranking of 40 candidates, parent-child
chunks and the original 0.725 refusal threshold. The Gemini profile uses
`gemini-3.5-flash-lite`, `answer@v2` and the citation guard.

* Hit@5 counts questions with at least one matching passage. Recall@5 averages
  the share of required evidence found per answerable question. All required
  evidence reached the top five for 221 of 240 questions.
* Citation support averages the fraction of citations matching gold evidence
  per answerable question, with a refusal scoring zero. Answer F1 measures
  token overlap. Neither measure is a human rating of factual correctness.
* Refusals are scored separately on the 80 unanswerable and 240 answerable
  questions. Near-misses ask for missing details about topics present in the
  corpus. The other 35 ask for external information.
* Timings include concurrent workloads and, for hosted runs, pacing. Use the
  latency columns only to describe these runs. See the separate
  [performance benchmark](performance/README.md) for latency by stage,
  search throughput and memory at three index sizes.

## Question analysis

The original and expanded Kubernetes sets share 159 unchanged questions.
We matched complete question records, excluding the replaced duplicate
`C-U01`. Both runs used the same 147 pages. The generator changed from
Gemini 2.5 Flash to 3.5 Flash Lite. The comparison describes two runs and
does not isolate the effect of the model.

| Shared questions | Previous | Current |
| --- | ---: | ---: |
| Hit@5 | 120/128 | 120/128 |
| Recall@5 | 90.23% | 90.23% |
| Citation support | 80.73% | 81.90% |
| Answer F1 | 0.5349 | 0.5411 |
| Correct refusals | 31/31 | 31/31 |
| False refusals | 10/128 | 9/128 |

Across the full benchmark, 221 of 240 answerable questions had all required
evidence in the top five, nine had partial evidence and ten had none.
Of the 14 answerable questions that received a refusal, nine had at least
one matching passage in the top five and five had none. These groups overlap
with the retrieval counts. A partial match may still leave a question unanswered.

The [per-question scores](question-scores.csv) include current results for
all 320 questions and prior scores for the 159 matches. Filter on
`answerable = 1` for retrieval, citation support and F1. A blank
`prior_refused` marks a question outside the matched set.

## Gemini request accounting

| Citation guard outcome | Kubernetes | FastAPI | Total |
| --- | ---: | ---: | ---: |
| Declined before generation | 31 | 33 | 64 |
| Accepted first response, including refusals | 160 | 79 | 239 |
| Accepted after a citation retry | 8 | 8 | 16 |
| Fell back to extractive after citation checks | 1 | 0 | 1 |

Of the 80 correct refusals, the score threshold accounted for 58. The
generator declined the other 22. The threshold also blocked 6 answerable
questions. All 226 non-refusals carried a citation. A retrieved citation
counts as valid even if its passage lacks the gold evidence.

The two runs made **282 API requests** including retries. There were 256
initial requests after thresholding, 17 citation re-asks and 9 extra
attempts after connection or service errors. Of the 17 re-asks, 16 passed
the guard and one required an extractive fallback.
Provider usage on completed responses totaled 468,364 input tokens
and 17,643 output tokens. There were 0 empty completions.
The two ledgers report API attempts and token usage by corpus.

## Per-profile results

The same ten profiles ran on each corpus. The two ledgers retain the
profile hashes, chunk counts, errors, ingestion times and latency percentiles.

- Kubernetes [table](RESULTS.md) and [ledger](ledger.json)
- FastAPI [table](fastapi/RESULTS.md) and [ledger](fastapi/ledger.json)

## Reproduce the comparison

From the repository root, install the local models and score both corpora in
separate indexes. Each invocation writes per-question details to the ignored
`runs/` directory alongside that corpus's ledger. Use `--resume` to skip
completed profiles with matching question and profile fingerprints.

```bash
uv sync --locked --extra local
export VECTOR_STORE=chroma EMBEDDING_CACHE_PATH=.contextly/embeddings.db
export PYTHON_DOTENV_DISABLED=1
profiles=(profiles/ladder/0[1-7]-*.toml profiles/ci.toml profiles/production.toml)
uv run --no-sync contextly bench "${profiles[@]}"
uv run --no-sync contextly bench "${profiles[@]}" --corpus evals/fastapi/corpus \
  --golden evals/fastapi/golden.jsonl --ledger results/fastapi/ledger.json
uv run --no-sync python scripts/summarize_benchmarks.py \
  01-fixed 02-overlap 03-section 04-bm25 05-bge-dense 06-bge-hybrid 07-heuristic-rerank ci production
```

To include the hosted run, supply `GEMINI_API_KEY` in the environment and
add `profiles/production-gemini-35-lite.toml` to the array before running
both benchmarks. Add `production-gemini-35-lite` to the summary command.
This sends retrieved public passages and questions to Google and consumes
API quota. Check project limits first. The standard CLI can retry transient
errors and re-ask for citations. It does not enforce a daily project limit.
The recorded run used an external pacing wrapper that counted attempts,
spaced request starts by at least 4.25 seconds and stopped on a quota error.
The wrapper recorded provider token counts and checkpointed each completed
item. It left prompts, citation checks and scoring unchanged.

The [original 160-question benchmark](archive/k8s-160/README.md) includes
all 14 historical ladder profiles and a Gemini 2.5 Flash run. It used a
different model and question mix. The independent [agent evaluation](agent.json)
and [ingestion benchmarks](ingest/README.md) use separate tasks and do not
contribute to these scores.
