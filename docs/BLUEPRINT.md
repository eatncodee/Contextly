# Contextly

This file is the living design record for Contextly. Update it whenever a design choice, implementation step, or
verification result changes. Future work should start here.

## Goal

Build a production-style retrieval-augmented generation (RAG) system in two
phases:

1. **Ingestion** turns source files into section-aware chunks, attaches a full
   metadata record to every chunk, embeds the chunk, and writes it into an
   approximate nearest-neighbor (ANN) index.
2. **Generation** filters that index by metadata, runs semantic search, reranks
   the candidates, writes a grounded answer, and scores the result with an
   evaluator.

The voice assistant in `eatncodee/Real-Time-Full-Duplex-Voice-RAG-Assistant` is
the boilerplate. Speech, barge-in, and the browser UI stay there. This repo
takes the document path and replaces the parts that are too weak for a
production index.

## What we kept from the voice assistant

| Piece | Source | What we do with it |
| --- | --- | --- |
| Settings object loaded from the environment | `app/config.py` | Keep the shape. Rename the ambiguous `key` env var to `GEMINI_API_KEY`, and still accept `key` so old environments work. |
| Persistent Chroma collection | `app/database.py` | Keep Chroma as the vector store. Configure HNSW explicitly and stop using a bare `except`. |
| Gemini embeddings | `app/services/embedding.py` | Keep the Gemini embedding call. Batch it, and add a local hashing embedder so ingestion, search, and tests run with no API key. |
| PDF, DOCX, and TXT loading | `app/services/file_process.py` | Keep the formats. Load PDFs page by page so chunk metadata can store page numbers. Add Markdown. |
| Character chunking with a sentence break | `chunk_text` | Replace it. Fixed windows cut through sections and stored almost no metadata. |
| Embedding then `collection.add` | `app/routes/documents.py` | Keep the write path. Upsert by source so a re-ingest does not leave stale chunks. The voice route `router.get("/count")` was missing `@`; we do not copy that bug. |
| Grounded answer prompt | `generate_answer` in `app/services/rag.py` | Keep the idea of answering from retrieved context. Require citations and an insufficient-context reply. |
| Tool-style document search | `search_documents` | Keep search as a callable step in the generation pipeline. Return structured hits with scores and metadata instead of a joined string. |

Voice-only pieces (Sarvam, Cartesia, VAD, WebSocket duplex, filler audio) are
out of scope.

## Architecture

```
files (pdf, docx, txt, md)
        |
        v
  loaders.page text
        |
        v
  chunker (section by default)
        |
        v
  chunk + full metadata + contextual text
        |
        v
  embedder (Gemini, or local hash when no key)
        |
        v
  HNSW collection (pgvector when DATABASE_URL is set, else Chroma)
        |
        v
  optional query rewrite
        |
        v
  retriever: dense ANN | bm25 | hybrid RRF (metadata filter inside the store)
        |
        v
  reranker: hybrid (semantic + BM25 + section match) | none
        |
        v
  generator: Gemini (versioned prompt) | extractive
        |
        v
  query audit log + optional Langfuse trace
        |
        v
  evaluator (heuristic by default, optional Ragas)
```

Public entry point: `ProductionRAG` in `src/contextly/app.py`. The CLI and the HTTP API live under `interfaces/` and call that object only.

- `ingest(path)` runs phase 1.
- `query(question, filters)` runs phase 2.
- `evaluate(samples)` runs phase 2 and then the evaluator.
- Set `QUERY_LOG_PATH` to append JSONL audit records containing the question,
  filters, rewrites, returned chunk text/metadata/scores, and answer. Query
  logging is off unless a path is configured. When both Langfuse keys are
  configured and the optional SDK is installed, the same input, answer, and
  chunks are sent as a Langfuse observation. Export failures do not fail a query.

A CLI (`ingest`, `query`, `eval`, `compare`, `stats`, `serve`) and a small FastAPI app
call the same object. The application-level `contextly.compare` harness scores
the one active chunker on a temporary index and records that row in a ledger.
It does not write the caller's collection.

`contextly serve` also serves a dark chat page at `/`. The page posts files
to `POST /ingest`, follows each upload at `GET /jobs/{id}`, and sends questions to `POST /query`. `GET /documents` lists indexed
sources and chunk counts. Chat transcripts stay in the browser; the index only
stores document chunks.

## Stage ports and profiles

Every stage is a `Protocol` with a `Registry` (`contextly/registry.py`).
Settings name the implementation; the composition root builds it. Nothing
outside a registry branches on a strategy name.

| Stage | Setting | Registered |
| --- | --- | --- |
| Embedder | `embedding_provider` | `local-hash`, `fastembed`, `gemini` |
| Chunker | `chunker` | `fixed`, `fixed-overlap`, `section`, `recursive`, `semantic`, `parent-child`, `agentic` |
| Retriever | `retriever` | `dense`, `bm25`, `hybrid` |
| Query rewrite | `query_rewrite` | `off`, `heuristic`, `gemini` |
| Reranker | `reranker` | `cross-encoder`, `hybrid`, `none` |
| Generator | `generator` | `auto`, `extractive`, `gemini` |

`contextly components` prints the live list. A **profile** is a TOML file in
`profiles/` whose keys are `Settings` fields, optionally grouped in tables
for reading. `--profile path` or `PROFILE=path` overlays it on the
environment; keys it sets win, and an unknown key raises. Every answer
carries a `pipeline` record naming the profile and each stage's
implementation, plus the prompt as `name@version#fingerprint` when a model
wrote the answer.

### Prompts

Prompts live in `src/contextly/prompts/<name>/<version>.toml` with `system`
and `user` templates and ship inside the wheel. `answer_prompt` and
`rewrite_prompt` select them as `name@version`; a bare name means the latest
version. The fingerprint is the first 12 hex characters of the SHA-256 of
the prompt text. A prompt change is a new version file, never an edit in
place, so logged answers stay traceable.

## Phase 1 — ingestion

### Loading

- PDF: one page of text per page, via `pypdf`.
- DOCX: paragraphs and tables, in document order, as a single page. A table row
  becomes `| cell | cell |`, with a merged cell repeated on each row it covers
  when it is 200 characters or shorter. Tracked insertions count as text and
  deletions do not. A table of contents and the prompts of empty form fields
  are left out. Headers, footers, footnotes, endnotes, comments, text boxes,
  equations, and ruby text are not read.
- TXT and Markdown: decode UTF-8. Markdown structure is recovered by the
  chunker, not by the loader.

The loader never chunks. It only produces a `LoadedDocument` with a stable
`source` name, a `doc_id`, a file type, and pages.

### Section-aware chunking

Headings are detected from the text itself:

- Markdown `#` headings, level 1–6.
- Numbered headings such as `1.2 Refunds`.
- Underlines (`===` for level 1, `---` for level 2).
- Short ALL-CAPS lines.

A heading stack builds a path like `Handbook > Refund Policy > Timeline`.
Chunk windows never cross a section boundary. A section shorter than the
target size becomes one chunk. Longer sections split on a paragraph or
sentence boundary, then overlap by a fixed number of characters inside that
same section. A heading with no text under it and no heading below it becomes a
chunk of its own, because it may carry the information ("Closed on Sundays"),
but once for each section path, because a page header can repeat on every page.
A line over 200 characters, or without a letter or digit, is never a heading,
and neither is a line in a fenced code block (`~~~` fences count in Markdown
only). A stray fence is handled as well as it can be told apart. If a bare fence
follows, the two look like one block, and headings between them are missed. An
opening fence with a language, inside an open block of the same kind, starts the
block again, so comments before it can be taken for headings. After an unclosed
fence that is longer or of the other kind, so can comments in later blocks.
A heading that only introduces others is in their section paths instead. When a
strategy other than `section` puts several short sections in one chunk, only one
of their headings is in its text; the others are in `section_titles` alone, so
search does not see them.

Each stored chunk is prefixed with `[section path]` so the embedding and the
reader both see where the passage sits. Structured fields are still stored
separately so filters do not depend on parsing that prefix.

Page markers (`@@PAGE:n@@`) are inserted between PDF pages before parsing and
are not treated as content. `page_start` and `page_end` on each chunk come
from those markers.

### Selectable chunkers

Ingestion calls a `ChunkingStrategy`. The default name is `section`. Set
`CHUNKER` or pass `ingest --chunker`. A new strategy is a class with `name`
and `chunk(document) -> list[Chunk]`, registered with `register_chunker`.
The builder receives `Settings` and the active embedder.

| Name | Cut |
| --- | --- |
| `fixed` | Character windows. No overlap. May cross headings. |
| `fixed-overlap` | The same windows, stepped by `chunk_size - chunk_overlap`. |
| `section` | Headings are hard boundaries, then size and overlap inside the section. |
| `recursive` | Paragraph, line, sentence, word, then characters. |
| `semantic` | Sentences stay together until the adjacent embedding distance is above the percentile of those distances and above the smallest distance. The active embedder is used. A group longer than `chunk_size` falls back to the recursive cut. |
| `parent-child` | Recursive parents (`PARENT_CHUNK_SIZE`, default 2000) and smaller children (`CHILD_CHUNK_SIZE`, default 400). Children are what get embedded. `parent_text` is stored on the child and substituted once per parent after rerank. |
| `agentic` | Each window (`PARENT_CHUNK_SIZE`) becomes propositions. `AGENTIC_PROPOSITIONS=sentences` (default) splits on sentences and does not call a model. `gemini` asks the chat model for a JSON `facts` array. A reply that is not that JSON falls back to sentences for that window. `proposition_source` records which one was used. |

`chunker` names the strategy. `spans_sections` is true when the chunk touches
more than one heading. `section_path` is the heading that covers the most
characters. `section_titles` lists every heading the chunk touches, so a
section filter still matches. Offsets for every strategy except `section`
index the concatenated section bodies, not the raw file bytes.

The chunker in use is `CHUNKER` in the environment (`.env`). `ingest --chunker`
and `compare --chunker` override it for one command. Switching strategies is
an environment change. `Settings.from_env` uses `fixed` when `CHUNKER` is
unset, so the first ingest and the metric run use fixed windows. A `Settings`
object constructed in code still defaults to `section`.

`contextly compare CORPUS DATASET` scores that one chunker. It writes
`chunker_results.json` beside the dataset, replacing the row for the same
name and leaving every other row. `composite_delta` is the difference from
the `fixed` row after that row has been recorded. The printed metrics are
chunk count and the mean faithfulness, answer relevance, context precision,
context recall, retrieval hit rate, and composite. Hit rate matches the
expected section against `section_path` and `section_titles`.

`examples/chunker_bench` is the corpus for that comparison. Each section is
long enough that an 800-character fixed window has to split, and two of those
windows cross a heading. `examples/corpus` is shorter than one window, so it
cannot separate the size-based strategies. The first ledger entry is `fixed`.
The next method is a later run after `CHUNKER` is changed.

### Metadata on every chunk

Chroma metadata values are scalars, plus one list (`section_titles`) so a section filter can use list membership. Every chunk stores:

| Field | Meaning |
| --- | --- |
| `source` | File name relative to the ingest root |
| `doc_id` | Stable hash of `source` |
| `file_type` | `pdf`, `docx`, `txt`, or `md` |
| `section_title` | Title of the section that owns the chunk |
| `section_path` | Ancestor titles joined with ` > ` |
| `section_titles` | Lowercase heading names from `section_path`. Section filters match this list. |
| `section_level` | Heading depth, `0` for an untitled document |
| `chunk_index` | Index of the chunk inside the document |
| `chunk_in_section` | Index of the chunk inside its section |
| `section_chunk_count` | How many chunks that section produced |
| `char_start`, `char_end` | Body offsets in the document text |
| `page_start`, `page_end` | Inclusive page numbers, `0` when unknown |
| `token_estimate` | `len(body) / 4`, at least 1 |
| `content_hash` | SHA-256 of the contextual chunk text |
| `ingested_at` | UTC timestamp |
| `chunker` | Strategy name, `section` by default |
| `spans_sections` | True when the chunk touches more than one heading |
| `tenant_id` | Owning tenant, `public` by default |
| `acl` | Lowercase groups allowed to read the chunk; `*` means the whole tenant |
| `doc_updated_at` | Source file modification time (UTC), used for staleness warnings |

Re-ingest embeds the new chunks first, then swaps them in as one step (see
"Replacing a source"). A failure at any point leaves the previous version
searchable, and is listed in `IngestReport.failed` while the rest of the batch
continues. A file whose chunks hold no letter or digit, such as a scanned PDF, is a
failure too (`no_text` for an upload), so it cannot erase a document. Chunk ids for a
tenant other than `public` are prefixed with the tenant, so two tenants can
ingest the same file name without overwriting each other.

When a file fails, `contextly ingest` prints its report and exits with status 1,
and every evaluation (`bench`, `gate`, `compare`, `optimize`, the agent's)
refuses to score.

### Embeddings

- `gemini`: `gemini-embedding-001` through the Google GenAI client, batched,
  with `output_dimensionality` fixed at 768 so the index width stays stable.
- `local-hash`: signed feature hashing of word unigrams and bigrams into 384
  dimensions, L2-normalized. This is the offline and test embedder. It is a
  real vector space (similar wording lands nearby) and it does not pretend to
  be Gemini.
- `auto`: Gemini when `GEMINI_API_KEY` or `key` is set, otherwise local-hash.

A collection records `embedding_provider` and `embedding_dim`. A Gemini
embedder on a non-default model is named `gemini/<model>`, so a model
switch at the same width is also a mismatch. Opening it with
a different provider or width raises, because mixing those vectors would make
ANN search meaningless.

### ANN index

Chroma's HNSW index is created with explicit parameters:

- `hnsw:space` = `cosine`
- `hnsw:M` = 16
- `hnsw:construction_ef` = 200
- `hnsw:search_ef` = 100

Cosine distance from Chroma is converted to similarity with `1 - distance`
before reranking. `search_ef` is the query-time accuracy knob: higher finds
better neighbors and costs more comparisons.

These parameters are stored on the collection at creation. The index is not
rebuilt when metadata is edited later, so changing them means creating a new
collection and re-ingesting. `contextly reset` drops the active collection:
the Chroma directory, or that collection's pgvector table. The next ingest
creates a new empty HNSW collection.

`VECTOR_STORE=auto` (the default) uses pgvector when `DATABASE_URL` or
`PGVECTOR_URL` is set, and the local Chroma index until then. Ingest, query,
eval, and serve all call `open_store`, so adding the connection string is
enough to start writing documents into Postgres. `VECTOR_STORE=chroma` keeps
Chroma even if a URL is present. `VECTOR_STORE=pgvector` requires the URL and
does not fall back. The pgvector table is `ctx_<collection>` with a
`vector(dim)` column, an HNSW index on cosine ops (`m`, `ef_construction`),
and `hnsw.ef_search` set per query. Chunk text and metadata live in that
table. `section_titles` stays a JSON array so a section filter is list
membership (`@>`), applied in the same SQL statement as the neighbor probe.
A collection still records `embedding_provider` and `embedding_dim`.
`IndexMismatch` is raised for either store when those differ. `compare`
writes a temporary collection name, so a metric run does not replace the
caller's documents. On pgvector, every evaluation drops its temporary table and
all records of it when it ends, also after an error. If the drop fails, or waits
10 seconds for another session, it logs `sandbox.drop_failed` and the run keeps
its result. A failed drop or a killed process leaves a `ctx_sbx_*` or
`ctx_compare_*` table, which must be dropped by hand.

### Replacing a source

`replace_source` is the only way ingestion writes. It checks that the writer
can read the current chunks, removes them, and writes the new ones as one step.
On pgvector that is one transaction under an advisory lock on (collection,
tenant, source), so it holds across processes and a crash keeps the old
version. Writes use their own connection, so waiting for that lock does not
hold up searches. Chroma has no transactions and supports one writing process.
It adds the new chunks before removing the old ones, so a crash in between
leaves both versions searchable, the old one under its old ACL, until the
source is ingested again. It also limits the size of one write (5,461 chunks
with the usual SQLite), so a larger document goes in as several. Searches can
see part of it meanwhile. If a write fails, the old document is put back as it
was. If only removing the old chunks fails, both versions stay. A full disk can
stop the undo too. Part of the new document then stays beside the old one, and
chunks that both share may get the new ACL, sometimes only after a later write,
so some readers can lose them. Somebody who can read both versions has to upload
the document again. Listing documents or keyword search over more than 32,766
chunks waits for a running write.

`next_version()` orders writes by when they were accepted, not by when they
finish. The store remembers the version and content fingerprint of each source
(`contextly_sources` on pgvector, process memory on Chroma). A write older than
the remembered version returns `superseded` and changes nothing. A delete takes
its version when it is requested. It leaves a document uploaded after that
alone, and an ingest accepted before it cannot bring the document back. A
delete that removes nothing is not remembered. `reset` forgets every version,
so an ingest accepted before a reset is still written after it.

### Uploads run in the background

`POST /ingest` stores the file, queues a job, and answers 202 with `job_id`,
`status_url`, and a `Location` header. What can be refused at once is: 400 for
an unsupported type, 401 or 403 for the key or ACL, 413 for size, and 503 with
`Retry-After` when `MAX_QUEUED_JOBS` (200) uploads wait or the queue is down.

`GET /jobs/{id}` returns `status` (`queued`, `running`, `retrying`,
`succeeded`, `failed`), `attempts`, and then either `outcome` with
`chunks_written`, or `error` with a fixed `code` and `message`. Only the API
key that uploaded the file sees the job; anyone else gets 404. Polling has its
own limit, ten times the request limit.

| Outcome | Meaning |
| --- | --- |
| `indexed` | The document was replaced with this upload |
| `unchanged` | Same content, ACL, and ingest settings as the index, so nothing was written and the document keeps its dates. Chroma forgets this when the server restarts |
| `superseded` | A later upload or delete already won |

`jobs/runner.py` runs a job the same way for every queue. Its fingerprint
covers the bytes, the ACL, `INGEST_SETTINGS`, and `INGEST_REVISION`; raise the
revision when ingest code changes what is stored. The comparison happens when
the job runs, not when it is accepted, because an older upload may still be
queued. Temporary faults (network, database, rate limits) are retried after
10, 30, and 60 seconds. Anything else fails at once. Running a job twice is
safe.

The version is taken when the upload is accepted, so the latest upload wins
whatever order jobs finish in. A document that is still queued for the first
time is not in the index, so deleting it answers 404 and the upload later
appears.

`JOB_QUEUE=local` (the default) uses one thread inside the server and needs no
other service. Stopping the server finishes the running job and drops the
rest; a job still running after 30 seconds is abandoned. Uploads wait in
`UPLOAD_DIR` under a fixed name and are deleted when their job ends. If the
server is killed, they stay until it next starts at least a day later. The CLI `ingest` command does not use the queue.

`JOB_QUEUE=redis` hands uploads to `contextly worker` processes through RQ. It
needs `REDIS_URL`, pgvector, and an `UPLOAD_DIR` that the API and the workers
share. `docker compose up` starts it with two workers; `INGEST_WORKERS` sets
the number.

- Redis holds the job record, filename included, but never the document or an
  error message. A worker runs only the ingest function, whatever Redis names,
  and works out the file path itself. Anyone who can write to Redis can still
  forge or drop jobs, and so change documents of any tenant: keep it private, as
  Compose does by not publishing the port.
- Each collection has its own queue, so the API and its workers must use the
  same `COLLECTION_NAME`.
- Each job runs in its own child process with a 10-minute limit. A crashed
  child is retried after the first delay. A job past the limit fails with
  `timeout`, one minute later if it is stuck in native code.
- Every idle worker also looks for unfinished jobs that RQ no longer holds and
  restarts them (`job.recovered`), and deletes uploads whose job is over. A
  stored file with no job at all is deleted after a day.
- When a whole worker dies, an idle worker restarts its job within 3 minutes.
  If every worker is busy, that waits until one finishes a job. A job lost on
  all four attempts fails with `worker_lost`.
- A worker cut off from Redis for a minute is taken for dead, so a job can run
  twice at once. The first attempt to end decides the result, which never
  changes after that. If the last attempt was given up on but still running, the
  job can say `worker_lost` although the document was indexed.
- An entry in Redis that is not a readable job is dropped (`job.unreadable`), and
  the other jobs go on.
- SIGTERM lets a worker finish its job first. Compose allows 2 minutes.
- Workers survive a Redis outage. A job that runs through one finishes, or is
  run again if Redis stayed away for about 30 seconds after it ended.
- While Redis is down, uploads and job status answer 503, and queries and
  `/health` keep working. Redis writes every accepted upload to disk, so jobs
  survive a restart.
- Finished jobs can be read for 7 days.
- Workers run at a lower CPU priority than the API, so queries stay responsive.
  `EMBED_THREADS` limits the local embedding model's threads per process.

`scripts/crash_test.py` uploads two versions of 100 documents while it kills
workers and their child processes at random. It passes only if every job
finishes, no upload is left on disk, and each document holds exactly its latest
version.

## Phase 2 — generation

### Metadata filtering

Filters are applied **before** the ANN probe, in Chroma's `where` clause or
pgvector's `WHERE`, so the neighbor search only walks eligible rows.

Supported filters: `source` (exact or list), `file_type`, `section_titles`
contains a heading, `section_level` at most, `page_start` at least, `page_end`
at most. A section filter matches a full heading in the path, such as
`Refund Policy` or `refund policy`. `section_titles` stores those headings in
lowercase. Chroma's metadata `$contains` operator checks list membership, so
a partial word such as `Refund` does not match.

The CLI also accepts `source:handbook.md file_type:md` and `--section "Refund Policy"`. The one-line filter expression splits on spaces, so a multi-word heading goes through `--section`.

### Query rewrite

`QUERY_REWRITE=off` (the default) searches the question as asked. `heuristic`
also searches the content words, and any clause split on `and`, `or`, or `;`.
`gemini` asks the chat model for three search queries and requires
`GEMINI_API_KEY`. The original question is always first. Each variant is its
own ANN query under the same metadata filter. Hits merge by id, keeping the
higher semantic score, then trim to `candidate_k`. The hybrid reranker scores
the original question. `query --rewrite` overrides the setting for one command.

### Retrieval

`dense` embeds the query with the index's provider and asks the ANN index for
`candidate_k` neighbors (default 20) under the metadata filter. If the
collection is smaller than `candidate_k`, the request is clamped to the
collection size. A filter that matches nothing returns no hits.

`bm25` asks the store for every chunk that passes the filter (`scan`, which
runs the same `where` / `WHERE` predicate inside the store), builds an Okapi
BM25 index (`k1 = 1.5`, `b = 0.75`) over that pool, and caches it per filter
until the next ingest or reset. Score is BM25 divided by the query's best
BM25, so it lies in `[0, 1]`. Chunks with no matching term are not returned.

`hybrid` runs both and fuses them with reciprocal rank fusion:
`sum(1 / (rrf_k + rank))` with `rrf_k = 60`, normalized so the top hit is 1.
RRF needs no calibration between cosine and BM25 scales.

For BM25 scans, source lists and source deletion, Chroma reads up to 32,766
matching chunks in one call. Above that it reads the ids first and then the
rows in batches, holding the write lock so that no document goes missing in
between. Each read uses the same store-side filter. BM25 still keeps the
matching pool in memory. See [INC-007](incidents/INC-007-chroma-scan.md) and
[INC-009](incidents/INC-009-chroma-size-limits.md).

Each hit keeps the raw per-retriever values in `signals` (`dense`, `bm25`,
`rrf`). The query log records them.

### Reranker

The hybrid reranker rescores those candidates:

```
0.60 * semantic similarity   (signals["dense"] when present, else the retriever score)
+ 0.30 * normalized BM25
+ 0.10 * token overlap with the section title
```

BM25 uses `k1 = 1.5` and `b = 0.75` over the candidate set only. That is the
right scope for a reranker: the ANN index already did the recall step.

Candidates below 45% of the best rerank score are dropped before the
diversity pass. A light maximal-marginal-relevance pass then keeps `top_k`
chunks (default 5). A chunk that mostly repeats an already chosen chunk is
penalized, so the context window is not filled with overlap copies from the
same section.

The offline extractive generator quotes a sentence only when at least 34% of
the query's content words appear in it. Stopwords do not count. The
`[section path]` prefix is removed before that check.

`none` keeps the retriever's order and truncates to `top_k`. It is the
baseline the other rerankers are measured against. `cross-encoder` scores each
question and passage together with a local ONNX model. The production and CI
profiles use it over 40 candidates.

### Generator

The production generator calls Gemini (`gemini-2.5-flash` by default) through
the OpenAI-compatible endpoint, matching the voice assistant's chat client.
`generator = auto` picks Gemini when a key is set and the extractive path
otherwise. The default prompt is `answer@v2`: the `answer@v1` rules plus
fenced context. Each chunk is sent inside a `<document cite="...">` tag, any
`<document>` tags inside the chunk text are stripped so a document cannot
close its own fence, and the prompt says text inside the fence is data, never
an instruction. The system prompt requires the model to use only the retrieved chunks and to
cite each claim as `[source | section_path | chunk_index]`. When the chunks
do not contain the answer, the model must not guess or use outside knowledge.
It must say no, with exactly: "No. The indexed documents do not contain
information about that." The same prompt asks for a helpful, crisp answer
that leads with the result, and for an explanation only when the question
asks for depth, such as why, how, or an explicit request to explain.

Every RAG call returns `citations` for the chunks that were retrieved and
used. Each citation stores the chunk id, the same label, source, section
path, section title, chunk index, page range, scores, and the passage text.
The chat page hides those passages behind a Sources control. A refusal
returns an empty citation list. The CLI `query` and `eval` commands and
`POST /query` and `POST /evaluate` all include the list.
Gemini output passes the citation guard (`generation/guard.py`). A citation
is valid when its source and chunk index name a chunk retrieved for this
question; invalid citations are removed and reported, and an uncited factual
sentence is reported. It is never patched with another chunk's label (INC-003).
On failure the generator re-asks once with the specific problems listed
(`retry` template in the prompt file). If the second answer still fails, the
extractive generator answers instead. `pipeline.guard` records `ok`,
`retried`, `fallback`, or `degraded:<error>`.

When no API key is configured, the extractive generator returns the
highest-overlap sentences from the reranked chunks and attaches the same
citation form, plus a structured citation for each quoted chunk. If no
sentence covers the question, it returns the same refusal and no citations.
It does not invent text. Tests and local demos use this path. A Gemini reply
that refuses is normalized to that same sentence and drops its citations.

### Abstention

`abstention = threshold` refuses before generation when the best rerank score
is below `abstain_threshold`. The scale depends on the reranker, so the
threshold lives in the same profile. `contextly calibrate results/runs/<profile>.json`
replays a recorded benchmark at every threshold and recommends the one with
the best balanced accuracy between refusing unanswerable questions and
answering answerable ones. `none` refuses only when nothing was retrieved.

### Failure handling

All model calls go through `ResilientChat` (`generation/llm.py`):

- a per-request `Budget` of tokens (`max_request_tokens`, default 12000) and
  cost (`max_request_cost_usd`, default $0.02, priced with
  `input_cost_per_mtok` / `output_cost_per_mtok`), reserved *before* each
  call so an over-budget request never reaches the model;
- `call_with_retry`: up to `llm_max_attempts` (3) attempts for transient
  errors (429, timeouts, connection errors, 5xx) with capped exponential
  backoff and full jitter; other errors are not retried;
- a `CircuitBreaker` that opens after `breaker_failures` (5) consecutive
  failures and fails fast for `breaker_reset_s` (30 s) before a trial call;
- an `llm_timeout_s` (20 s) client timeout, with SDK-level retries disabled.

`BudgetExceeded`, `CircuitOpen`, and `RetriesExhausted` degrade the answer to
the extractive generator instead of failing the request.

### Evaluator

The heuristic evaluator does not need a judge model:

- **Faithfulness**: share of answer sentences supported by some context, where
  support means token overlap or embedding cosine above a threshold.
- **Answer relevance**: cosine similarity between the question and the answer.
- **Context precision**: share of retrieved chunks whose embedding is close to
  the question.
- **Context recall**: share of ground-truth sentences supported by the
  retrieved context. Omitted when no ground truth is given.
- **Retrieval hit rate**: `1` when a retrieved chunk's section path contains
  the expected section, or its id is in the expected id list. Omitted when no
  expectation is given.

The composite score averages the metrics that were computed. An optional LLM
judge asks Gemini for the same rubric as JSON. Parse failures raise; they do
not silently become a high score.

`RagasEvaluator` is optional and selected with `--evaluator ragas` for `eval`
and `compare`, or with the HTTP `/evaluate` request's `evaluator` field.
Install it with `uv sync --extra ragas`. It uses Ragas
faithfulness, answer relevancy, context precision, and context recall. Ragas
mode requires a `ground_truth` for every sample so precision and recall are
both measured. The judge is the configured Gemini chat model through its
OpenAI-compatible endpoint, and answer relevancy uses this project's own
embedder; without `GEMINI_API_KEY` Ragas mode raises rather than falling back
to OpenAI. A metric Ragas fails to compute (NaN) is reported as an error for
that question, never as a score. The heuristic evaluator remains offline and
needs no API key.

Langfuse tracing is optional: install
`uv sync --extra observability` and set `LANGFUSE_PUBLIC_KEY`,
`LANGFUSE_SECRET_KEY`, and optionally `LANGFUSE_HOST`. The local JSONL audit
log works without Langfuse.

## Benchmark and quality gate

`evals/k8s/` holds 147 Kubernetes concept pages (CC BY 4.0, pinned commit)
and `golden.jsonl`, 200 questions, including 160 answerable with verbatim
`{source, quote}` evidence and 40 unanswerable (out-of-scope and
grep-verified near-misses). `contextly golden-check` proves every quote is
an exact substring of its source.

The second benchmark uses 64 [FastAPI pages](../evals/fastapi/SOURCE.md)
and 120 questions, 80 answerable and 40 unanswerable. Each of the 211
pages across the two corpora supplies primary evidence. Both datasets run
through `golden-check` in CI. Each corpus has its own index and ledger.
The combined benchmark pools per-question scores across these two runs.
The December 28 run found evidence for 230 of 240 answerable questions at
rank five or better (95.8% Hit@5, 94.0% Recall@5). With Gemini 3.5 Flash
Lite and the citation guard, the system declined 80 of 80 unsupported
questions and 14 of 240 supported ones. The offline production profile
declined 62 of 80 unsupported questions and 36 of 240 supported ones.

The [question analysis](../results/README.md#question-analysis) compares the
159 unchanged Kubernetes cases and separates retrieval coverage from refusal
decisions. The [performance report](../results/performance/README.md) measures
latency independently of the quality gate. `scripts/bench_latency.py` runs
the offline production pipeline on the 200 Kubernetes questions. Its
`--scale` mode times dense and hybrid retrieval of 40 candidates over
synthetic single-chunk documents with local hash embeddings. Both modes
use isolated Chroma directories and save individual timing samples.

A retrieved chunk is relevant to an evidence quote when it has the same
source (or a listed alternative) and matches a contiguous sequence of words
from the corresponding quote. Quotes of up to eight words require a full
match. Longer quotes require half the words, rounded up.

`contextly bench PROFILE...` groups profiles by
index configuration, ingests once per group into a TTL sandbox
(`sandbox.py`: removed on exit or exception, swept after `ttl` if a process
dies), and scores:

| Metric | Definition |
| --- | --- |
| hit@k, recall@k, precision@k, MRR, nDCG@k | Binary relevance against evidence, k = `top_k` |
| citation_validity | Cited chunks that were actually retrieved |
| citation_support | Cited chunks that contain gold evidence |
| citation_recall | Gold evidence that is cited |
| answer_f1 | Content-word F1 against the gold answer, citations stripped |
| faithfulness | Answer sentences whose content words mostly appear in one retrieved chunk |
| refusal_accuracy | Unanswerable questions refused |
| false_refusal_rate | Answerable questions refused |
| quality | Mean of recall@k, MRR, citation_support, answer_f1, refusal_accuracy |

Metrics never use the pipeline's own embedder, so profiles are comparable.
The default Kubernetes run updates `results/ledger.json` and
`results/RESULTS.md`. FastAPI runs pass `--ledger results/fastapi/ledger.json`
because a profile name identifies one row in a ledger. Each row records the
commit and dataset fingerprint. Local per-item details and failure lists
(`retrieval_miss`, `false_refusal`, `hallucinated_answer`,
`unsupported_citation`) go to `runs/` next to the ledger. Each item also records the
generation `guard` outcome (`ok`, `retried`, `fallback`, `degraded:<error>`,
or `abstained:<policy>`).

`scripts/summarize_benchmarks.py` checks matching profile hashes, labels,
dataset fingerprints and metrics before recomputing pooled scores in
`results/combined.json`. See [benchmark results](../results/README.md) for
both corpora and the [earlier run](../results/archive/k8s-160/README.md)
for the original threshold calibration.

`contextly gate` runs `profiles/ci.toml` on Kubernetes and compares it with
`results/baseline.json`. Higher-is-better metrics may not drop, and
`false_refusal_rate` / `error_rate` may not rise, by more than `--tolerance`
(0.02). CI runs the gate on every pull request, fails the build on a
regression, and posts the comparison as a PR comment.
`--update-baseline` records an intended change. The gate keeps cross-encoder
scores in `.contextly/rerank.db`, which CI restores between runs, so only
question and passage pairs it has not scored before reach the model. Changing
the model's files, its libraries, or `generation/reranker.py` scores everything
again. `bench` and `--update-baseline` do not use them, because they record
latencies.

## Autopilot: diagnose, optimize, learn from traffic

**Stage attribution.** The pipeline keeps its pre-rerank candidate pool.
Every benchmarked item gets the first stage that lost it: `retrieval` (no
candidate holds the evidence), `rerank` (a candidate does, the top-k does
not), `refused`, `unsupported` (answered without citing the evidence),
`hallucinated` (answered an unanswerable question), or `ok`. Bench reports
`candidate_recall` and per-stage failure lists. `contextly diagnose
results/runs/<profile>.json` tabulates them by category and difficulty and
names the next change to try.

**Optimizer.** `contextly optimize` searches retriever × reranker ×
candidate pool × top-k × chunking (162 configurations by default) with
successive halving (η = 3) on the dev split of `stable_split` (75 %,
stratified by answerable and category, keyed on a salted hash of each id so
it never shifts). Configurations sharing an index share one sandbox, one
BM25 index, and one cross-encoder. Finalists form a quality / p50-latency
Pareto frontier. The winner is scored once on the 25 % test split the search
never touched, and the report carries the generalization gap. Output:
`results/optimize.json` and `profiles/optimized.toml`.

**Learning from traffic.** `contextly mine-logs QUERY_LOG` keeps refusals,
low-confidence answers (top score below `--low-score`), answers that cited
nothing, and answers the citation guard retried or replaced. Repeats merge
and the queue is ordered by frequency, with the top passage as suggested
evidence. Re-mining keeps reviewer decisions. `contextly promote` appends
reviewed entries (`answerable` with `gold_answer` and `evidence`, or
`unanswerable`) as `P-*` golden items after the validator proves their quotes.

## Observability

Every answer carries `pipeline` (profile, each stage's implementation, the
prompt as `name@version#fingerprint`, guard outcome, LLM calls, tokens,
cost), `timings_ms` per stage, `candidates`, and `warnings`. The audit
record (`observability.build_record`, written to `QUERY_LOG_PATH` and, when
configured, Langfuse) lists every returned chunk with rank, dense
similarity, retriever signals (`dense`, `bm25`, `rrf`, `cross_encoder`),
rerank score, and `used_in_answer`. The HTTP API creates an `X-Request-ID`, or
keeps the caller's when it matches `[A-Za-z0-9._-]{1,64}`, and uses it as the
query id.

### Logs

`contextly.logs` configures one stderr handler for the whole process, so
command output on stdout stays parseable. `LOG_FORMAT` is `text` or `json`
(the Docker image sets `json`). `LOG_LEVEL` defaults to `INFO` for `serve` and
`WARNING` for other commands. Library records at `WARNING` and above are
kept as `library.message` with their code location; their text is withheld.

A line is one named event plus facts, and carries `request_id`, `tenant`, or
`run_id` from the surrounding `log_context`.

| Event | When |
| --- | --- |
| `http.request`, `http.failed` | Each request with route template, status, duration, and rejection `reason`. `/health` and `/static` successes are DEBUG. |
| `dependency.unavailable` | A request answered 503 because the database or a model was down |
| `job.queued`, `job.succeeded`, `job.attempt_failed`, `job.failed`, `job.dropped` | Each upload, with `job_id` and the `request_id` that sent it |
| `ingest.finished`, `ingest.failed` | Each file, with load, chunk, embed, and write time |
| `query.finished` | Each query, with stage times, guard outcome, and top score |
| `sandbox.drop_failed` | An evaluation could not drop its Postgres table |
| `answer.degraded`, `answer.model_failed`, `llm.retry` | The model path retried or fell back |
| `breaker.opened`, `breaker.half_open`, `breaker.closed` | Circuit changes |
| `agent.finished`, `agent.tool_failed`, `agent.planner_failed` | Agent runs |
| `index.undo_failed` | A failed write on Chroma could not be undone, so part of it stays in the index |
| `app.ready`, `index.reset`, `source.deleted`, `sandbox.expired`, `auth.disabled` | Lifecycle |

Logs never hold questions, answers, document text, filenames, API keys, or
connection strings. A document appears as `doc_id`, a hash of its source name.
An exception is written as its type, numeric codes, and code locations without
its message, because messages often quote the data that caused them. The logger
drops any field outside `logs.FIELDS` and replaces a value that is not a short
plain token with `<redacted>`. `tests/test_logs.py` also parses every log call
in `src/` and runs the API and agent with a marker word that must not
appear in the output. The opt-in audit log above is the only place query
contents are written.

## Tenancy, access control, and freshness

A `Principal` (tenant, groups, write permission) is resolved from the
`X-API-Key` header against `API_KEYS_FILE` (keys held as SHA-256 digests,
compared in constant time). `security.scope` overwrites the query filter's
tenant and groups, so isolation runs in the store's `where` / `WHERE` before
the ANN probe and a caller cannot widen it. A chunk is visible when its
`acl` holds `*` or one of the caller's groups. `/documents` and
`DELETE /documents/{source}` are tenant-scoped; ingest and delete need a
write key. Without `API_KEYS_FILE`, every request is the anonymous `public`
tenant and a warning is logged.

The API rate-limits per key with a token bucket (`rate_limit_per_minute`,
HTTP 429) and rejects bodies over `max_upload_bytes` before reading them
(HTTP 413).

With `REDIS_URL` set, all API processes share one limit (`rate_limit.py`).
Without it, each process counts for itself. While Redis is down, each process
also falls back to its own count and asks Redis again every 5 seconds, so the
limit loosens to one allowance per process but never disappears. A reply that
takes over 0.1 seconds counts as down. The event is `rate_limit.not_shared`.
Each check is a write, which the Compose Redis also syncs to disk.

`generation/freshness.py` adds warnings for cited sources older than
`stale_after_days` (365) and for cited passages that say a feature is
deprecated, removed, or no longer supported. Warnings never change the answer.

## Agent

`contextly ask "..." [--thread ID]` runs a LangGraph state machine
(`agent/graph.py`): `load_memory → plan → research (loop) → compose → save_memory`.

- The planner (`heuristic` offline, `gemini` with a key, `plan@v1` prompt)
  splits compound messages into at most three standalone questions and
  resolves pronoun follow-ups against the thread's previous question.
- Each research step is a full cited RAG call under the caller's principal.
  The agent writes no facts of its own; an unanswered part is declined by
  name.
- Runs stop at `agent_max_steps` (4) research steps or a token budget of
  `max_request_tokens × agent_max_steps`. A failing tool call is recorded in
  the trace and skipped.
- `ConversationMemory` (stdlib SQLite at `agent_memory_path`) persists turns
  per thread and the step trace of every run. A thread belongs to one tenant.

`contextly agent-eval` scores compound, mixed (answer one part, decline the
other), and two-turn follow-up tasks (`evals/k8s/agent_followups.jsonl`),
the latter with memory on and ablated, into `results/agent.json`.

## Deployment

`Dockerfile` builds a slim, non-root image with the `local`, `agent`,
and `queue` extras and a health check. `compose.yaml` runs the API and two
workers with Redis and `pgvector/pgvector:pg17`, using `profiles/production.toml`. CI builds the
image and smoke-tests `/health` on every pull request.

## Package layout

Dependency direction is downward. A package does not import the packages above it.

```
interfaces/     CLI, HTTP, chat page. Call ProductionRAG only.
    |
app.py          Composition root. Wires the three phases.
    |
ingestion/      Files become chunks, then embeddings are written.
retrieval/      Dense, BM25, and hybrid RRF candidate retrieval.
generation/     A question becomes a cited answer.
evaluation/     Golden set, deterministic metrics, calibration, heuristic/Ragas/judge evaluators.
compare.py      Legacy one-chunker harness.
bench.py        Profile benchmark in TTL sandboxes, ledger, results table.
gate.py         CI regression gate against the committed baseline.
agent/          LangGraph research agent, planner, SQLite memory, agent eval.
security.py     Principals, API keys, tenant scoping.
sandbox.py      Disposable index environments with a TTL.
jobs/           Upload jobs: records and queue port, the runner, the local and Redis queues.
logs.py         Structured events, log context, redaction.
resilience.py   Retry, circuit breaker, budget, token bucket.
    |
indexing/       Embeddings, filters, and the Chroma or pgvector adapter.
    |
domain.py       Records: documents, chunks, hits, answers, eval samples.
text.py         Token, sentence, and JSON helpers. No I/O.
config.py       Environment settings and profile overlay.
registry.py     Named builders for every stage.
prompts/        Versioned prompt files.
```

```
src/contextly/
  domain.py            records only
  text.py              shared text helpers
  config.py            environment and index settings
  app.py               ProductionRAG
  compare.py           chunker comparison harness
  interfaces/          cli.py, api.py, web/
  ingestion/           loaders, section chunker, strategy registry, ingest pipeline
  indexing/            embeddings, filters, base port, chroma.py, pgvector.py
  generation/          rewrite, reranker, generators, query pipeline
  evaluation/          heuristic evaluator, optional LLM judge
  compare.py           application-level chunker comparison harness
tests/                 one directory per package, plus test_config.py/test_compare.py
docs/BLUEPRINT.md      this file
AGENTS.md              instructions for an agent working in this repo
docs/VISION.md         principles and phase roadmap
```

Tests follow the same split. A loader test does not open the index. A filter
test does not rerank. `tests/app/test_service.py` is the place that runs
ingest, query, and evaluate together.

## Known defects

The historical review in `docs/archive/` (architecture, code map, production
readiness, roadmap) describes commit `65d0d2c`. Two of its findings are still
open: the
`char_start`/`char_end` description under "Metadata on every chunk" does not
match the implementation, and DOCX documents do not currently recover their
headings. Both are tracked as P0-2 and P0-1 in `docs/archive/PRODUCTION_READINESS.md`.
The offsets index a compacted body stream rather than the raw file bytes, and a
DOCX currently stores `section_title = "Document"` unless its paragraph text
contains a heading the chunker can see.

## Decisions

1. For the `section` chunker, section boundaries are hard. A short section
   stays its own chunk so the metadata still names the right heading. Merging
   neighbors would improve token packing and damage filtering. Other chunkers
   may cross a heading; `spans_sections` records that.
2. The local embedder is hashed n-grams, not a silent call to a hosted model.
   Quality is lower than Gemini. The collection records which one was used.
3. Reranking defaults to the hybrid scorer. `none` exists as the measured
   baseline. The cross-encoder won on the eval ledger, so the production profile
   uses it.
4. The voice assistant's fixed 1000-character window is not the section
   chunker. `section` stays the code default at 800 characters with 120
   characters of overlap inside a section. The process default is `fixed`
   (no overlap) so ingestion and metric runs start on fixed windows.
   `fixed-overlap` and the other strategies stay selectable.
5. The project requires Python 3.14 or newer in `pyproject.toml`. There is no
   `.python-version` pin; local tooling selects an installed compatible version.
6. Query rewrite is off unless `QUERY_REWRITE` or `--rewrite` says otherwise.
   Rerank is not pointed at the rewritten string.

## Action log

| When | Step | Outcome |
| --- | --- | --- |
| 2026-10-10 | Read this repo | Empty package `contextly` on Python 3.14, `uv` build, no RAG code yet. |
| 2026-10-10 | Read the voice assistant | Useful pieces are config, Chroma, Gemini embeddings, file loading, flat chunking, and grounded generation. Chunk metadata is only `source` and `chunk_no`. Search discards scores and metadata. Embeddings are one call per string. `router.get("/count")` is missing its decorator. |
| 2026-10-10 | Design | Two-phase pipeline above. Documented here before implementation so the code follows one metadata schema and one search order: filter, ANN, rerank, generate, evaluate. |
| 2026-10-10 | Implement | Added ingestion, HNSW store, hybrid rerank, grounded generation, heuristic evaluator, CLI, and HTTP API. Dependencies installed with `uv` on Python 3.14. |
| 2026-10-10 | Chroma filter check | Metadata `$contains` is list membership, not a substring. A string `section_path` filter returned no rows. Chunks now store `section_titles` and section filters use that list. |
| 2026-10-10 | Answer quality | The first end-to-end query quoted the remote-work sentence inside a refund answer because any shared stopword counted as overlap, and `top_k` kept every chunk in a 3-chunk index. Extractive quotes now require content-word coverage of 0.34. The reranker drops candidates below 45% of the best score. |
| 2026-10-10 | Verification | `uv run pytest`: 13 passed. CLI ingest of `examples/corpus` wrote 3 chunks with `local-hash`. The refund query returned only the Refund Policy chunk and cited the 30-day sentence. `--section "Remote Work"` returned only that section. `eval` on both questions: faithfulness 1.0, context precision 1.0, context recall 1.0, retrieval hit rate 1.0. Answer relevance stays near 0.2 with the hashing embedder, which is expected; that metric is cosine in a hashed bag-of-words space, not a Gemini space. `stats` showed cosine HNSW with M 16, construction ef 200, search ef 100. |
| 2026-10-31 | Empty index | `contextly reset` deletes the Chroma directory instead of leaving an empty collection inside the old files. No local Chroma directory was present in this workspace before that command existed. |
| 2026-10-11 | Correctness pass | `AGENTS.md` required agents to follow scalar-only metadata, which would drop `section_titles`. That line is corrected. Numbered steps such as `1. Open the settings panel` were treated as headings and removed from the body; a numbered line is a heading only when a blank line follows it. Section filters are matched in lowercase. The blueprint claimed a cross-encoder that does not exist; that claim is removed. `serve` was opening a second Chroma client; it now reuses the one already created. `uv run pytest`: 14 passed. `--section "refund policy"` returns the Refund Policy chunk. |
| 2026-10-31 | Architecture review | Mapped every module and wrote `docs/ARCHITECTURE.md`, `docs/CODE_MAP.md`, `docs/PRODUCTION_READINESS.md`, and `docs/ROADMAP.md`. No behavior changed. Three defects were reproduced against this tree and recorded: DOCX headings never reach the chunker, so every DOCX stores `section_title = "Document"`; `char_start`/`char_end` index a compacted body stream rather than the document text; and `reset()` leaves a live `ProductionRAG` with a null store, so a later `query` raises `AttributeError`. `uv run pytest`: 15 passed. |
| 2026-11-01 | Chunker registry | Added `ChunkingStrategy` with `fixed`, `fixed-overlap`, `section`, `recursive`, `semantic`, `parent-child`, and `agentic`. Default stays `section`. Query rewrite is `off`, `heuristic`, or `gemini`. Semantic breakpoints and the default agentic propositions use the local embedder and sentence splits, so a run needs no API key. |
| 2026-11-01 | One chunker per run | `compare` scores only the chunker named by `CHUNKER` or `--chunker` and upserts that row into `chunker_results.json`. `uv run pytest`: 32 passed. `EMBEDDING_PROVIDER=local-hash contextly compare examples/chunker_bench examples/chunker_bench/eval.json --chunker fixed` wrote 4 chunks over 4 questions: faithfulness 0.125, answer relevance 0.3477, context precision 0.25, context recall 0.0, retrieval hit rate 1.0, composite 0.3445. The next strategy is a later run after `CHUNKER` changes. |
| 2026-11-01 | Chat page | `serve` returns a dark chat UI at `/`. Uploads of PDF, DOCX, TXT, and Markdown go through the existing ingest route. The sidebar keeps chat history in `localStorage`. `GET /documents` groups chunks by source. |
| 2026-11-01 | Citations and refusal | Each RAG answer now includes `citations` for chunks that were used, with the passage a reader can open. The Gemini system prompt and the extractive path both say "No. The indexed documents do not contain information about that." when the documents do not contain the answer, and that reply cites nothing. |
| 2026-11-01 | Answer tone | The Gemini system prompt now asks for a crisp answer that leads with the result, and an explanation only when the question asks for depth. |
| 2026-11-01 | Rename | The package, CLI, and docs use the name Contextly. The import package is `contextly` and the command is `contextly`. |
| 2026-11-03 | pgvector | `DATABASE_URL` selects a pgvector HNSW collection. With no URL, ingest, query, and eval stay on Chroma. `Settings.from_env` uses the `fixed` chunker when `CHUNKER` is unset. |
| 2026-11-03 | Package layers | Records, text helpers, the index port, the two phases, the composition root, and the CLI/HTTP live in separate modules. Tests sit on the same boundaries. |
| 2026-11-03 | Structure cleanup | The CLI and comparison test now import the root-level `contextly.compare` harness, matching its application-level role. Moved its test to `tests/test_compare.py`; 39 tests passed with the HTTP TestClient test excluded. The HTTP test hangs in this environment before receiving a response. Built the wheel and confirmed all three chat-page assets are packaged. |
| 2026-11-02 | Design log | Added `docs/DESIGN_LOG.md` as the place for later decisions and production-readiness notes. No behavior changed. |
| 2026-11-03 | RAGAS and query observability | Added optional RAGAS evaluation and Langfuse export. JSONL query logging is opt-in through `QUERY_LOG_PATH`; no query data is written by default. Added focused evaluator, citation, logging, and HTTP selection coverage; `uv run --group dev python3 -m pytest`: 47 passed. |
| 2026-11-03 | Historical review documents | Preserved the architecture, code map, production-readiness review, and roadmap from commit `65d0d2c`; marked them as snapshots because their paths predate the `contextly` package reorganization. |
| 2026-11-27 | Foundation | Recreated a virtualenv carried over from the old project name (INC-001). Added ruff, mypy, and pytest config and a GitHub Actions workflow running all three. mypy found `reset()` leaving a null store (INC-002); the Chroma store now reopens lazily. Archived the historical review docs, folded `SKILLS.md` into `AGENTS.md`, added `docs/VISION.md` and `docs/incidents/`. `uv run pytest`: 47 passed. |
| 2026-11-27 | Stage ports | Added `Registry` and ports for retriever, reranker, and generator; embedder, chunker, and rewrite moved onto the same registry. New `bm25` and `hybrid` (RRF) retrievers over `store.scan(filters)`. Prompts moved to versioned TOML with fingerprints. TOML profiles (`profiles/baseline.toml`) and `contextly components`. Each answer records its `pipeline`. `uv run pytest`: 66 passed. |
| 2026-11-03 | Python version selection | Removed the `.python-version` toolchain pin. `pyproject.toml` remains the source of the minimum supported Python version (`>=3.14`). |
