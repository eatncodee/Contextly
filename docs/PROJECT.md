# Contextly: everything in one place

Every feature, every number and how each part is built. Checked against the code and the recorded result files on
30 December 2026. The benchmark is from 28 December, search speed from 29 December, and uploads from 25 December.

- [In short](#in-short)
- [What is unique](#what-is-unique)
- [Features](#features)
- [All the numbers](#all-the-numbers)
- [Improvements, before and after](#improvements-before-and-after)
- [Problems found and fixed](#problems-found-and-fixed)
- [How each part is built](#how-each-part-is-built)
- [What is good about it](#what-is-good-about-it)
- [What it cannot do](#what-it-cannot-do)
- [What the metrics mean](#what-the-metrics-mean)

## In short

Contextly answers questions from your documents. Every answer cites the passages it used, and the system checks those
citations. When the documents do not hold the answer, it says so in one fixed sentence. This kind of system is called
RAG (retrieval-augmented generation).

It has two main setups, and their numbers must not be mixed:

- **Hosted**: Gemini 3.5 Flash Lite writes the answer, and the citation guard checks it. Profile
  [`production-gemini-35-lite`](../profiles/production-gemini-35-lite.toml).
- **Offline**: no API key and no language model. The answer is made of sentences quoted from the documents. Profile
  [`production`](../profiles/production.toml).

Both use the same search, so their search scores are the same.

| | |
| --- | --- |
| Unsupported questions declined, hosted | **80 of 80**, including 45 of 45 that sound on-topic |
| Supporting evidence in the top five results | **230 of 240** questions (95.8%). The simple baseline: 104 of 240 (43.3%) |
| Share of all required evidence in the top five | **94.0%**. Baseline: 41.5% |
| Rank of the first useful passage (MRR@5, 1.0 is best) | **0.893**. Baseline: 0.296 |
| Citations that hold the labeled evidence, hosted | **86.8%**. Offline: 49.1%. Baseline: 26.5% |
| Answerable questions wrongly declined, hosted | **14 of 240** (5.8%). Offline: 36 (15.0%). Baseline: 99 (41.3%) |
| Benchmark | 320 questions on 211 pages: 147 Kubernetes, 64 FastAPI. Every page is covered |
| Uploads lost or mixed up in the crash test | **0 of 200**, with 5 workers and 4 child processes killed |
| Slowest upload reply | **39 ms**, before 35.6 s. The document itself takes longer to become searchable |
| Finding 40 candidates in 4,872 passages, offline | **55 ms** median. A full answer takes 1.68 s, on a laptop CPU |
| Vector search in 100,000 synthetic records | **12.94 ms** median, one client |
| Choices for each stage | 7 chunkers, 3 retrievers, 3 rerankers, 3 embedders, 2 vector stores |
| Automated tests | 379 collected by pytest |
| Code | About 10,200 lines of Python and 5,300 lines of tests |

The sources are linked under [All the numbers](#all-the-numbers).

## What is unique

Compared with the usual simple way to build RAG: cut text into chunks, search by vector, and send the results to a model.

- **A citation is checked, never patched.** A citation counts only if it names a passage that was retrieved for this
  question. If the check fails, the model gets one more try with the exact problems listed. After that the system
  quotes the documents instead.
- **Declining is a measured feature.** 80 of the 320 benchmark questions have no answer in the documents. 45 of those
  are near-misses: on the right topic, but asking for a detail that no page states.
- **The benchmark survives a change of chunker.** Labels are exact quotes from the pages, not chunk ids. So any two
  ways of cutting text can be compared on the same questions.
- **It says which stage lost each question**: search, reranking, refusal or citation. A score becomes a next step.
- **It can search for its own best setup.** The optimizer tries 162 setups on one part of the questions and scores the
  winner on questions that the search never saw. It is built and tested, but the full run is not recorded yet.
- **It learns from real use.** Weak answers in the query log become a review queue, and reviewed items join the benchmark.
- **A pull request that lowers quality fails.** CI runs 200 benchmark questions on each one.
- **Memory is tested by taking it away.** The agent's follow-up questions run with memory and without it.
- **It works offline.** Reading, search, quoted answers, the tests and the quality gate need no API key. The local
  models are downloaded once.

## Features

### Reading documents

- PDF, DOCX, TXT and Markdown, from the command line, the API or the chat page.
- **Seven chunkers**: `fixed`, `fixed-overlap`, `section`, `recursive`, `semantic`, `parent-child` and `agentic`
  (splits text into single statements).
- Parent-child search: small passages are searched, and the larger passage around them is used for the answer.
- Each passage stores its source, section path, position, page numbers for PDFs, tenant, access groups and file date.
- **Three embedders**: a hashing one that needs no model, BGE-small on the CPU, and Gemini.
- An embedding cache. The same text is embedded once per model.
- Damaged files and invalid file names are refused with a clear error.

### Uploads in the background

- An upload answers 202 at once. `GET /jobs/{id}` shows its progress, number of attempts and result.
- Two queues: a thread inside the server (default), or Redis with as many worker processes as you want.
- **Replacing a document is one step.** On Postgres it is one transaction, so a crash keeps the old version.
- **The newest upload wins**, even if an older one finishes later. A delete follows the same order.
- An unchanged upload is recognised and skipped.
- Temporary faults are retried after 10, 30 and 60 seconds. With Redis, a job has a 10-minute limit.
- When a Redis worker dies, an idle one restarts its job within 3 minutes. Jobs that the queue library drops are found and
  restarted.
- At most 200 uploads wait. After that the API answers 503 with a time to try again.
- Workers run at low CPU priority, so questions come first.

### Search

- **Three retrievers**: `dense` (vector search with HNSW), `bm25` (keywords) and `hybrid`, which joins both lists by
  rank (reciprocal rank fusion).
- **Three rerankers**: `none`, `hybrid` (a weighted mix that also removes near-copies) and `cross-encoder` (a model that
  reads question and passage together).
- Filters by source, file type, section, heading level and page. They run inside the store's own query.
- Small tenants still get full results: with pgvector 0.8 or later the index keeps searching until enough rows pass the
  filter.
- The keyword cache notices a write from any process, so it does not serve deleted text.
- Query rewriting: `off`, `heuristic` or `gemini`. Several versions of a question can be searched together.
- Two vector stores: Chroma on local disk, or PostgreSQL with pgvector.

### Answering

- Each citation carries the source, section, passage number, page range, scores and the passage text.
- The **citation guard** checks every citation, asks again once, then falls back to quotes.
- **Two layers of refusal**: a score limit before the model is called, then the model's own refusal. Every refusal is the
  same sentence and has no citations.
- Text inside a document is fenced and marked as data, and fence markup inside it is removed. This makes it harder for a
  document to give the model orders.
- Warnings when a cited page is older than 365 days, or says that a feature is deprecated or removed.
- Five versioned prompts. Each answer records the prompt's name, version and fingerprint.

### Research agent

- Command line: `contextly ask "..." --thread ID`. Built with LangGraph.
- Splits a message into up to three questions, answers each one through the same cited path, and names the parts that the
  documents do not cover.
- Understands follow-ups such as "how do I limit it?" from the section that the last answer cited.
- Memory in SQLite survives a restart, and a conversation belongs to one tenant.
- Every run has a step limit and a token limit, and its steps are saved.

### Measuring

- `bench` scores profiles, saves after each one, and can resume. `gate` compares a pull request with the baseline.
- `golden-check` proves that each evidence quote is in its page, word for word.
- Metrics for search, citations, answers, refusals and errors. Refusals are split into off-topic and near-miss.
- `calibrate` tries refusal limits on one part of the questions and reports on the other.
- `eval` scores your own questions with an offline scorer, or with RAGAS judged by Gemini.
- Benchmark indexes live in temporary sandboxes, which are removed after the run or when they expire.

### Autopilot

- `diagnose`: where each question was lost, by category and difficulty, with advice on what to change.
- `optimize`: 3 retrievers × 3 rerankers × 2 candidate pools × 3 result sizes × 3 ways to chunk = 162 setups. Weak ones
  drop out early. It also reports the best trade-offs between quality and speed. **No full run is recorded yet.**
- `mine-logs`: collects refusals, low scores, missing citations and guard failures from the query log. The most frequent
  come first.
- `promote`: adds reviewed items to the benchmark, after checking their quotes. Questions of private tenants stay out
  unless they are allowed.

### Security

- Each tenant and group sees only its own documents. The server sets the tenant from the API key, so a caller cannot
  choose another one.
- Keys are held in memory as SHA-256 digests and compared in constant time. A key can be read-only.
- A writer cannot replace or delete a document that is hidden from them, or give access to groups they are not in.
- Rate limits per key, with a separate one per address before login. With Redis, all API processes share one limit.
- Uploads over 20 MB are cut off while they arrive.
- A Redis worker runs the ingest function and no other, whatever Redis says.

### When something fails

- Each question has a limit of 12,000 tokens and $0.02, checked **before** the model is called. The cost uses the prices
  in the settings.
- Model calls: 20-second timeout, up to 3 attempts with random waits, and a circuit breaker after 5 failures in a row.
- If the model fails or the budget is used up, the user still gets a quoted answer or the refusal.
- If Redis fails, questions keep working. If Postgres restarts, the store connects again.

### Seeing what happens

- Structured logs, as text or JSON, with a request id on each line. They never hold questions, answers, document text,
  file names or keys. A test runs the app with a marker word and checks that it stays out of the logs.
- An optional query log and optional Langfuse traces. **These do hold questions, answers and passages.** The query log is
  off by default on the command line and on in the Docker image.
- Every answer records its setup, time per stage, tokens, cost and guard result.

### Running it

- A command line with 19 commands, an HTTP API, and a chat page with uploads, sources and a document list.
- `docker compose up` starts the API, two workers, Redis, and Postgres with pgvector. The image runs as a non-root user.
- One TOML file picks every stage. A misspelled setting is an error, not a silent default.
- Five CI jobs: checks and tests, tests with real Postgres and Redis, a crash test, the quality gate, and a Docker build
  that must answer a health check.

## All the numbers

### The main benchmark

320 questions: 240 with an answer in the documents, 80 without. Kubernetes and FastAPI have separate indexes, and the
question results are pooled. One run for each profile and corpus, 28 December 2026.

| | Baseline | Offline | Hosted |
| --- | ---: | ---: | ---: |
| Evidence in the top five (Hit@5) | 104/240 (43.3%) | **230/240 (95.8%)** | **230/240 (95.8%)** |
| Required evidence found (Recall@5) | 41.53% | **93.96%** | **93.96%** |
| MRR@5 | 0.296 | **0.893** | **0.893** |
| nDCG@5 | 0.328 | **0.900** | **0.900** |
| Citation support | 26.46% | 49.10% | **86.81%** |
| Answer F1 (shared words with the reference) | 0.127 | 0.179 | **0.491** |
| Unsupported questions declined | 64/80 | 62/80 | **80/80** |
| Of these, near-misses | 30/45 | 27/45 | **45/45** |
| Of these, off-topic | 34/35 | 35/35 | **35/35** |
| Answerable questions wrongly declined | 99/240 (41.3%) | 36/240 (15.0%) | **14/240 (5.8%)** |
| Errors | 0 | 0 | 0 |

Source: [combined.json](../results/combined.json), explained in the [benchmark report](../results/README.md). The
baseline is the profile `01-fixed`: fixed windows of text, hashing vectors, vector search and quoted answers.

With this many questions, the likely ranges (95% Wilson intervals, calculated for this page) are:

| Hosted result | Measured | Likely range |
| --- | ---: | ---: |
| Evidence in the top five | 95.8% | 92.5% to 97.7% |
| Unsupported questions declined | 100% | 95.4% to 100% |
| Answerable questions wrongly declined | 5.8% | 3.5% to 9.6% |

### Each corpus, hosted

| | Kubernetes | FastAPI |
| --- | ---: | ---: |
| Pages, questions | 147, 200 | 64, 120 |
| Evidence in the top five | 151/160 (94.4%) | **79/80 (98.8%)** |
| Required evidence found | 91.6% | **98.8%** |
| Citation support | 84.0% | **92.5%** |
| Unsupported questions declined | **40/40** | **40/40** |
| Answerable questions wrongly declined | 10/160 | 4/80 |

Sources: [Kubernetes](../results/RESULTS.md), [FastAPI](../results/fastapi/RESULTS.md).

### Each kind of question, hosted

| Kind | Questions | Evidence in top five | Required evidence found | Citation support | Wrongly declined |
| --- | ---: | ---: | ---: | ---: | ---: |
| Version | 22 | 22 | 100.0% | 90.9% | 2 |
| Comparison | 24 | 24 | 97.9% | 86.1% | 1 |
| Factual | 72 | 70 | 97.2% | 88.9% | 1 |
| Numeric | 29 | 28 | 96.6% | 87.9% | 3 |
| Procedural | 54 | 51 | 94.4% | 93.5% | 2 |
| Definition | 14 | 12 | 85.7% | 71.4% | 0 |
| Needs several passages | 25 | 23 | 76.0% | 70.7% | 5 |

Calculated from [question-scores.csv](../results/question-scores.csv) and the categories in the two golden sets. The
groups are small, so read them as a guide.

### Where the hosted run lost questions

| First stage that lost it | Questions |
| --- | ---: |
| Nothing lost | 286 of 320 |
| Reranking: evidence was found but missed the top five, in full or in part | 17 |
| Citation: the answer did not cite all the evidence it had | 9 |
| Refusal: the evidence was there, but it declined | 7 |
| Search: no evidence among the 40 candidates | 1 |
| Answered a question that has no answer | 0 |

All required evidence was among the candidates for 236 of 240 questions, and in the top five for 221. Source:
[combined.json](../results/combined.json), `counts.stages`.

### What the citation guard did

| Result | Questions |
| --- | ---: |
| Declined before the model was called | 64 (58 rightly, 6 wrongly) |
| First reply accepted, refusals included | 239 |
| Accepted after the second try | 16 |
| Replaced by quotes | 1 |

So 16 of the 17 replies that failed the check were accepted after the second try. All 226 answers had a citation. The two runs used 282
API requests, 468,364 input tokens and 17,643 output tokens. Source:
[request accounting](../results/README.md#gemini-request-accounting).

### Speed of the offline setup

200 Kubernetes questions, 4,872 passages, one client, on a laptop with four cores (Intel i5-10310U, 16 GB, no GPU):

| Stage | Median | 95% are faster than |
| --- | ---: | ---: |
| Find 40 candidates | **55 ms** | 94 ms |
| Rerank them with the cross-encoder | 1,618 ms | 2,197 ms |
| Decide and quote | 1 ms | 2 ms |
| Full question | **1,685 ms** | 2,250 ms |

Peak memory was 1,539 MiB. Source: [kubernetes.json](../results/performance/kubernetes.json).

### Search as the index grows

Synthetic records with hashing vectors, 200 searches for each row, on the same laptop. This covers search only, without
reranking or answers.

| Records | Vector search, median | Vector searches a second, 4 clients | Hybrid search, median | Added each second | Peak memory |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 3.59 ms | 462.3 | 8.34 ms | 1,355 | 189 MiB |
| 10,000 | 4.94 ms | 361.0 | 37.85 ms | 885 | 279 MiB |
| 100,000 | **12.94 ms** | **90.6** | 365.14 ms | 654 | 921 MiB |

With 100 times more records, median vector search took 3.6 times as long. Hybrid search took 44 times as long, because
keyword search scores every record. Medians are with one client. Source: [scale.json](../results/performance/scale.json) and the
[full report](../results/performance/README.md).

### Uploads

12 documents of about 18 KB from 4 uploaders on the same laptop, with Postgres, Redis and real embeddings:

| | Before | Now, Redis and 4 workers |
| --- | ---: | ---: |
| Slowest upload reply | 35.6 s | **39 ms** |
| Slowest upload reply, while questions run | 37.0 s and 37.7 s | **57 ms** |
| Question time, 95% faster than, during uploads | 5.8 s and 5.9 s | **3.0 s** |
| Documents a minute, no questions | **12.3** and 12.0 | 10.4 and 10.4 |
| Documents a minute, constant questions | **9.5** and 8.6 | 5.3 |

Two numbers mean two runs. Replies and questions became faster; total throughput became lower. Source:
[upload report](../results/ingest/README.md).

**Crash test:** 200 uploads (two versions of 100 documents) and 4 workers, with 5 whole workers and 4 child processes
killed at random. All 200 finished, 0 were lost, 0 documents were wrong and 0 files were left behind. 9 jobs were
retried. It used stand-in embeddings, so it tests correctness and not speed. Source:
[crash-test.json](../results/ingest/runs/crash-test.json).

### The agent

Offline setup, separate small task set. These are the weakest numbers of the project:

| Task | Successful |
| --- | ---: |
| Two or three questions in one message | 11 of 20 |
| Follow-up, with memory | **5 of 11** |
| Follow-up, without memory | 3 of 11 |
| One part answerable, one not | 2 of 8 |
| Follow-up that must be declined, with memory | 1 of 3 |
| Follow-up that must be declined, without memory | 2 of 3 |

All tasks with memory: 19 of 42. Source: [agent.json](../results/agent.json).

### The project itself

| | | Counted with |
| --- | ---: | --- |
| Tests | 379 | `pytest --collect-only`. Some need Postgres, Redis or a local model |
| Python code | 10,219 lines | `src/` |
| Test code | 5,326 lines | `tests/` |
| Web page | 1,046 lines | `src/contextly/interfaces/web/` |
| Incident write-ups | 7 | [incidents](incidents/README.md) |
| Profiles compared on both corpora | 10, so 3,200 question results | [combined.json](../results/combined.json) |
| Profiles in the older 160-question benchmark | 16, of them 14 ladder steps | [archive](../results/archive/k8s-160/RESULTS.md) |

## Improvements, before and after

### Search, step by step

The same 240 answerable questions, all offline:

| Setup | What changed | Evidence in top five | Required evidence found | MRR@5 |
| --- | --- | ---: | ---: | ---: |
| `01-fixed` | Start: fixed windows, hashing vectors | 104 (43.3%) | 41.5% | 0.296 |
| `02-overlap` | Windows overlap | 119 (49.6%) | 46.6% | 0.335 |
| `03-section` | Cut at headings instead | 113 (47.1%) | 44.7% | 0.325 |
| `04-bm25` | Keyword search | 203 (84.6%) | 82.8% | 0.718 |
| `05-bge-dense` | BGE-small vectors | 213 (88.8%) | 86.9% | 0.712 |
| `06-bge-hybrid` | Keywords and vectors together | 214 (89.2%) | 87.4% | 0.747 |
| `07-heuristic-rerank` | Weighted reranker | 209 (87.1%) | 85.5% | 0.720 |
| `ci` | Cross-encoder over 40 candidates instead | 224 (93.3%) | 92.0% | 0.829 |
| **`production`** | Parent-child passages | **230 (95.8%)** | **94.0%** | **0.893** |

The biggest gain came from replacing hashing vectors. The weighted reranker made search slightly worse, so production
does not use it. Source: [combined.json](../results/combined.json).

### Answers and refusals

| Change | Before | After |
| --- | ---: | ---: |
| **Gemini and the guard instead of quotes**: citation support | 49.1% | **86.8%** |
| The same: unsupported questions declined | 62/80 | **80/80** |
| The same: answerable questions wrongly declined | 36/240 | **14/240** |
| The same: answer F1 | 0.179 | **0.491** |
| **Refusal limit of 0.725**, offline, older 160 questions: declined | 13/32 | **19/32** |
| The same: answerable questions wrongly declined | **13/128** | 17/128 |

The first four rows compare two whole setups, so they do not show how much came from the model and how much from the guard. The last two
rows show the price of the limit. They come from the [older benchmark](../results/archive/k8s-160/RESULTS.md).

On the 159 Kubernetes questions that did not change since then, the newer hosted run kept the same search scores.
Citation support went from 80.73% to 81.90%, and wrong refusals from 10 to 9 of 128. The model changed too, from Gemini
2.5 Flash to 3.5 Flash Lite.

### Reliability and scale

| | Before | After | What caused it |
| --- | --- | --- | --- |
| Slowest upload reply | 35.6 s | **39 ms** | Uploads became background jobs |
| Question time during uploads, 95% faster than | 9.7 s with the first workers | **3.0 s** | Low priority and fewer threads for workers |
| Crash while replacing a document | The document could vanish | The old version stays (Postgres) | One transaction |
| Six processes opening a new Postgres collection | Failed in 4 of 5 rounds | Has a test in CI | A lock shared by all processes |
| Idle worker told to stop | 12 of 446 took 60 s | **120 of 120** in about 1 s | An unused thread is no longer started |
| Hybrid search in 100,000 records | Stopped with a database error | Works, 365 ms median | Reads in pages of 2,048 |
| Interrupted benchmark | 66 minutes lost | At most one profile lost | Saves after each profile, and resumes |

Sources: [uploads](../results/ingest/README.md), [INC-004](incidents/INC-004-lost-benchmark-run.md),
[INC-005](incidents/INC-005-non-atomic-replace.md), [INC-006](incidents/INC-006-jobs-lost-inside-the-queue.md),
[INC-007](incidents/INC-007-chroma-scan.md).

### The benchmark

- From 160 Kubernetes questions to 320 on two sets of documents. Every page now has a question.
- An audit repaired 65 of the first 160 questions. [Each change is listed](../evals/k8s/changes/2026-11-28-audit-repairs.md)
  with its reason.

## Problems found and fixed

- **Made-up citations** ([INC-003](incidents/INC-003-fabricated-citations.md)). The first version put the top passage's
  label on any sentence without a citation. An invented sentence then looked verified. A code review found it. Now
  nothing is patched: check, ask again, or quote.
- **A document could be lost** ([INC-005](incidents/INC-005-non-atomic-replace.md)). Replacing one was a delete and then
  an insert. A crash between the two lost it. A test now kills the process at exactly that point.
- **The queue library could lose an accepted upload** ([INC-006](incidents/INC-006-jobs-lost-inside-the-queue.md)). It
  had a gap between two of its own writes. The project's own crash test had passed twice, because it never hit that gap.
  Workers now compare a list of accepted jobs with the queue, and the crash test fails if it killed too little. All of
  this was found in review, before release.
- **One job could end twice.** A worker cut off from Redis was taken for dead, and its job ran again. The later result
  could overwrite the first. Now the first result is stored in one step and never changes.
- **A permission gap.** A writer could replace a hidden document by uploading the same file name. Now the API answers 403.
- **Metrics that looked too good.** A system that refused everything could score well, some scores rose when fewer
  passages came back, and a failed RAGAS score counted as perfect. Each was fixed and has a test.
- **Private text in logs.** A log line held the user's question. Now only listed fields can be logged, and a test
  checks every log call in the code.
- **A limit that did not carry over.** The refusal limit declined 65% of unsupported questions on the part it was chosen
  on, and 33% on the part it had not seen ([calibration](../results/archive/k8s-160/calibration.json)). So the limit is
  only a first filter, and the model decides the rest.

## How each part is built

| Part | How it works | Why |
| --- | --- | --- |
| Stages | Each is a small interface with a list of named versions. A profile picks one | A new method is added without changing its callers |
| Hybrid search | Joins two ranked lists by position | Vector and keyword scores are on different scales |
| Reranking | A local ONNX model (`ms-marco-MiniLM-L-6-v2`) scores 40 candidates and keeps five | Better order. It also takes most of the time |
| Passages | Children of 400 characters are searched, parents of 2,000 are read | Small text is easier to match, large text gives context |
| Tenants | The filter is part of the store's query | A caller cannot forget it |
| Vectors | One embedder for each collection. A mismatch is an error | Vectors of different models cannot be compared |
| Citation guard | Compares source and passage number with what was retrieved | Shows a missing citation instead of hiding it |
| Benchmark labels | Exact quotes, matched as unbroken runs of words | They stay valid when chunking changes |
| Order of uploads | A number is taken when the upload is accepted | A slow job cannot bring old text back |
| Worker recovery | A separate list of accepted jobs, and the first result wins | The queue's promise holds only between its own writes |
| Quality gate | 200 questions, offline. A tracked score may not get worse by more than 0.02 | No API cost, and the same models every time |
| Failures | A quoted answer or the refusal instead of an error | A model outage does not stop answers |

Tools: Python 3.14, FastAPI, LangGraph, Chroma, PostgreSQL with pgvector, Redis with RQ, BGE-small and a cross-encoder
through fastembed, Gemini, RAGAS, Langfuse, Docker and GitHub Actions. Full design: [BLUEPRINT.md](BLUEPRINT.md).
Decisions by date: [DESIGN_LOG.md](DESIGN_LOG.md).

## What is good about it

- **It says no.** All 80 unsupported questions were declined in the hosted run, and the 45 near-misses are the hard ones.
- **You can check each answer.** The passage is shown with it.
- **You can check each number.** Scores for each question and the raw timing samples are in the repository.
- **It shows what did not work**: the weighted reranker, the refusal limit alone, and lower upload throughput.
- **It covers the whole path**: reading, search, answers, agent, security, failures, logs, testing and delivery.
- **It was tested by breaking it.** Workers, child processes and connections are cut in tests, and the results are checked.
- **Mistakes became checks.** Most lessons in [AGENTS.md](../AGENTS.md) name the test or CI step that guards them.

## What it cannot do

- **No real users yet.** There are no numbers for uptime or real traffic. Speed was measured on one laptop.
- **The questions were drafted by AI models** from the same pages, and may share words with them. The refusal limit was
  chosen on some of these questions, so this is not a fully independent test.
- **The hosted result is one run on each corpus.** Its time per answer is not a fair speed number, because requests were
  spaced out to stay under a quota.
- **Offline it declines less well**: 62 of 80, and only 27 of 45 near-misses.
- **Questions that need several passages are weakest.** All required evidence was found 76.0% of the time on average.
- **The agent is early.** 5 of 11 against 3 of 11 is too small to prove that memory helps, and memory made it answer one
  more question that it should have declined. It works from the command line only.
- **Not recorded yet:** the full 162-setup optimizer run, agent scores with Gemini, and RAGAS scores.
- Hybrid search at 100,000 records managed 2.7 searches a second. Keyword search keeps all matching text in memory.
- Chroma allows one writing process, and a crash during a replace can leave both versions. Use Postgres for several
  workers.
- On one machine, background workers make uploads safer and replies faster, not the total work.
- The chat page cannot send an API key, so it works only while keys are switched off.
- Headings in DOCX files are not recognised. In Markdown, a `#` comment inside a code block is read as a heading, which
  garbles some citation paths.
- Citation support and answer F1 are automatic scores. No person rated the answers.
- The license allows noncommercial use only.

## What the metrics mean

- **Hit@5:** share of questions with at least one useful passage in the top five.
- **Recall@5:** share of the required evidence in the top five, averaged over questions.
- **MRR@5:** 1 divided by the rank of the first useful passage, averaged. 1.0 means always first.
- **nDCG@5:** a score for the order of the top five. Useful passages near the top count more.
- **Citation support:** share of an answer's citations that hold the labeled evidence, averaged over all answerable
  questions. A refusal counts as zero.
- **Answer F1:** how many words the answer shares with the reference answer.
- **Near-miss:** a question on a covered topic that asks for a detail no page states.
