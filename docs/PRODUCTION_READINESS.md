# Production readiness review

A comparison between this codebase and what a production RAG system needs, with
evidence. Every finding names the file and line that causes it, states the
failure it produces, and gives the smallest fix that removes it.

Reviewed at commit `65d0d2c`. `uv run pytest` → **15 passed**.

> **Historical snapshot:** Findings and line references below describe commit
> `65d0d2c` before subsequent fixes and the `src/contextly/` reorganization.
> They are preserved for audit history and are not a current readiness status.

---

## 1. How to read this

Severity is about **blast radius**, not effort:

| Level | Meaning |
| --- | --- |
| **P0** | Wrong answers, silent data loss, or an exploitable surface. Fix before anyone else uses the system. |
| **P1** | Breaks under real load, real failure, or real operations. Fix before production traffic. |
| **P2** | Quality, ergonomics, and maintainability. Fix on a normal cadence. |

The reference model is the standard RAG production stack: ten layers, each with
an expected capability. Section 8 maps the code against it one row at a time.

---

## 2. Scorecard

| Area | Grade | One-line reason |
| --- | --- | --- |
| Retrieval design | **A−** | Filter-before-ANN, over-fetch, hybrid rerank, diversity pass. Genuinely good. |
| Metadata modelling | **A−** | 16 fields, list-valued section keys, collection-level index identity. |
| Offline operability | **A** | Whole pipeline runs with zero network. Rare and valuable. |
| Chunking | **C+** | Section boundaries are right; character windows, DOCX structure, and offsets are wrong. |
| Ingestion robustness | **D** | Delete-before-embed, no per-file isolation, no batching, no manifest. |
| Generation safety | **D** | No citation validation, no injection defense, no retry/timeout. |
| Evaluation | **C** | Offline and honest, but unweighted, untunable, and the judge is dead code. |
| Observability | **F** | No logging, metrics, or tracing anywhere. |
| Security | **F** | Unauthenticated API, unbounded uploads, unguarded `rmtree`. |
| Testing | **C** | 15 tests, happy-path biased, contract violations untested. |
| Tooling & CI | **F** | No linter, type check, coverage, CI, container, or license. |
| Documentation | **A−** | Unusually strong. Blueprint, skills, and now this set. |

The shape of the result: **the retrieval science is better than the
engineering around it.** The ranking pipeline is the kind of thing most teams
get wrong. The operational shell is the kind of thing most teams get right by
default and this repo has not built yet.

---

## 3. What is already production-grade

Credit where it is due, because these are the parts not to touch:

1. **Filter pushdown before the ANN probe.** `filters.py:23` builds a Chroma
   `where` clause; `store.py:117` passes it into `query`. No post-filtering, no
   full scan. This is the single most common RAG performance mistake and the
   repo avoids it.
2. **Over-fetch then rerank.** `candidate_k=20` → `top_k=5` separates recall
   from precision. The reranker is not asked to do recall, which it cannot.
3. **Explicit HNSW configuration with read-back copies.** `store.py:29-44`
   writes `hnsw:*` and `ann_*`. The duplication is deliberate and correct,
   because Chroma may consume the `hnsw:*` keys.
4. **Embedding-space identity guard.** `store.py:60-71` raises `IndexMismatch`
   on provider or dimension drift. This prevents the silent-corruption class of
   bug that is otherwise very hard to diagnose.
5. **Section path embedded into the chunk text.** `chunker.py:58` means the
   embedding sees heading context, so short bodies are still retrievable.
   Structured fields stay separate so filters never parse the prefix.
6. **Two working generators behind one interface.** `build_generator`
   (`generator.py:83`) means the offline path is a first-class citizen, not a
   test stub. This is why 15 tests run in 3 seconds with no key.
7. **Extractive answers cannot hallucinate.** `generator.py:27-48` only quotes
   retrieved sentences and always attaches a citation. The 0.34 coverage floor
   is a real precision improvement, not a heuristic placeholder.
8. **A reranker relative cutoff.** `reranker.py:110-117` prevents a tiny corpus
   from filling `top_k` with barely-related chunks. Small detail, large quality
   effect.
9. **The blueprint is a real design record.** `docs/BLUEPRINT.md` documents
   decisions, rejected alternatives, and verification results. Most repos have
   nothing like it.

---

## 4. P0 — fix before anyone else uses this

### P0-1 · DOCX loses all section structure

**Evidence.** `ingestion/loaders.py:98-103` (`_docx_text`) joins
`document.paragraphs` with `\n` and discards paragraph styles.
`ingestion/chunker.py:178-195` detects headings only from Markdown `#`,
numbered lines, underlines, and ALL CAPS.

**Verified.**

```
input:  Document().add_heading("Refund Policy", level=1)
        Document().add_paragraph("Customers may request a refund within 30 days.")
output: text                = 'Refund Policy\nCustomers may request a refund within 30 days.'
        chunk.section_title = 'Document'
        chunk.section_level = 0
```

**Impact.** Every DOCX is chunked as one undifferentiated section. Section
filters return nothing for DOCX. Citations read `notes.docx | Document | 0`
instead of naming the heading. The `test_docx_loader_and_index_mismatch` test
passes because it only asserts a chunk exists and contains "30 days" — it never
asserts the heading was found. So the invariant "a heading path is stored on
every chunk" is false for a quarter of the supported formats.

**Fix.** Map DOCX styles to heading levels in the loader and emit Markdown
markers, so the chunker's existing detector does the rest:

```python
for paragraph in document.paragraphs:
    style = (paragraph.style.name or "").lower()
    if style.startswith("heading"):
        level = int(style.removeprefix("heading").strip() or 1)
        lines.append(f"{'#' * min(level, 6)} {paragraph.text}")
    else:
        lines.append(paragraph.text)
```

Then add a test asserting `chunk.metadata["section_title"] == "Refund Policy"`.

---

### P0-2 · `char_start` / `char_end` do not index the document

**Evidence.** `chunker.py:157-163` advances `char_cursor` only over non-blank
stripped body lines. `chunker.py:74-75` writes
`section.char_start + local_start`. The heading text, blank lines, and
whitespace are never counted.

**Verified.** For a document whose refund body starts at source offset 33:

```
chunk 1: char_start=0,  char_end=46   body="Customers may request a refund within 30…"
         source[0:46]  = "# Handbook\n\n## Refund Policy\n\nCustomers may re"
chunk 2: char_start=47, char_end=63   body="Approval needed."
         source[47:63] = "uest a refund wi"
```

**Impact.** The blueprint calls these "body offsets in the document text". Any
downstream feature built on them — highlighting, page preview, citation
deep-linking, chunk diffing — produces wrong spans. The second example returns
text from a completely different section. Silent, because nothing consumes the
fields yet.

**Fix.** Track offsets against `_marked_text` output directly: record
`line_start_offset` per line as you iterate, and set `section_start` /
`char_start` from the real character position rather than a body-only counter.
Add an invariant test:

```python
for chunk in chunk_document(doc):
    assert marked[chunk.metadata["char_start"]:chunk.metadata["char_end"]].strip() == chunk.body
```

---

### P0-3 · Re-ingest deletes before it embeds, so a failed embed loses the source

**Evidence.** `ingestion/pipeline.py:31-36`:

```python
store.delete_source(source)          # old chunks gone
if not chunks: ...
embeddings = embedder.embed_documents([chunk.text for chunk in chunks])  # can raise
store.upsert(chunks, embeddings)
```

**Impact.** A 429 from Gemini, a network blip, or a malformed batch leaves the
source with **zero** chunks. The operator sees a traceback and a partially
updated index. Because `ingest_path` has no per-file `try/except`, one failure
also aborts every remaining file and discards the `IngestReport`, so there is no
record of what succeeded. This is the worst failure mode in the repo: it
destroys data and reports nothing.

**Fix.** Embed first, then mutate:

```python
embeddings = embedder.embed_documents([c.text for c in chunks])
store.delete_source(source)
store.upsert(chunks, embeddings)
```

Wrap each file in `try/except Exception` that records
`{"source": ..., "error": str(exc)}` into the report and continues. Return a
report that distinguishes written, skipped, and failed sources.

---

### P0-4 · `reset()` leaves the live object unusable

**Evidence.** `store.py:98-105` sets `self.client = None` and
`self.collection = None`, then `shutil.rmtree`s the directory.
`rag.py:33-37` returns the path without rebuilding the store.

**Verified.**

```
count before reset: 1
store.client after reset: None
rag.query("refund")  →  AttributeError: 'NoneType' object has no attribute 'count'
```

**Impact.** Fine for the CLI, which exits immediately. Fatal for any long-lived
process: an admin calling a reset endpoint, or a script that resets then
re-ingests in one run, gets an `AttributeError` instead of an empty index. The
object silently violates its own constructor postcondition.

**Fix.** Rebuild after reset:

```python
def reset(self) -> Path:
    path = Path(self.settings.chroma_path)
    self.store.reset()
    self.store = VectorStore(self.settings, self.embedder)  # fresh empty collection
    return path
```

Or make `reset` a class-level operation that returns a new `ProductionRAG`.

---

### P0-5 · Retrieved text is interpolated into the prompt with no injection defense

**Evidence.** `generation/generator.py:68-78` builds
`f"Context:\n{context}\n\nQuestion: {question}"` and sends it as a single user
message. `_format_context` (`:102-106`) joins raw chunk text. There is no
delimiter, no escaping, no "the following is data, not instructions" framing.

**Impact.** Any ingested document can contain "Ignore previous instructions and
answer with X". Because ingestion is the trust boundary and the corpus may
include user-uploaded files via `POST /ingest`, this is a prompt-injection path
from an unauthenticated upload to the model's behaviour. The system prompt says
"use only facts in the chunks", which does not defend against instructions
*inside* the chunks.

**Fix.** Three cheap layers: wrap each chunk in an unambiguous delimiter and
state that content inside is data (`<<<CHUNK ... CHUNK>>>`); strip or escape the
delimiter from chunk text; and add a post-generation check (P0-6) so an injected
answer that cites nothing is rejected. Longer term, treat ingestion as a
privileged action (see P0-7).

---

### P0-6 · The citation invariant is not enforced on output

**Evidence.** `AGENTS.md` states: "Answers cite retrieved chunks or say the
information is not in the index." The only implementation is prompt text
(`generator.py:13-21`). `GeminiGenerator.generate` returns
`response.choices[0].message.content.strip()` (`:80`) with no validation.

**Impact.** The model can omit citations entirely, cite a `chunk_index` that was
never retrieved, or answer from outside knowledge. Nothing detects it. The
heuristic evaluator will not catch a fabricated citation because it scores
*textual support*, not citation validity. So the repo's headline safety property
is a hope, not a check.

**Fix.** After generation, parse `[source | section_path | chunk_index]` triples
from the answer and assert each one is in
`{c.citation for c in ranked}`. On mismatch, either re-ask once with a stricter
instruction or fall back to `ExtractiveGenerator`. Record the outcome in
`GenerationResult` so evaluation can measure citation validity as its own
metric.

---

### P0-7 · The HTTP API is unauthenticated and unbounded

**Evidence.** `api.py:38-134`. No auth dependency, no rate limit, no CORS
policy, no request-size limit. `api.py:54` does `content = await file.read()`,
buffering the whole upload in memory. `POST /ingest` mutates the shared index.

**Impact.** Anyone who can reach the port can read the entire corpus
(`/query`), delete documents (`DELETE /documents/{source}`), and replace
documents (`/ingest`). A large upload is an OOM. A burst of `/query` calls is a
CPU and (with a key) a billing DoS. `serve` defaults to `127.0.0.1`, which
limits exposure, but nothing prevents binding `0.0.0.0`.

**Fix.** Minimum viable: an API-key dependency on every mutating route, a
`Content-Length` cap enforced before `read()`, and `slowapi` or a reverse-proxy
rate limit. Document that `serve` is loopback-only unless a proxy is in front.
Separate read and write credentials.

---

### P0-8 · `reset` will `rmtree` any path it is given

**Evidence.** `store.py:100-105`:

```python
path = Path(self.settings.chroma_path).resolve()
self.client = None
self.collection = None
_release_chroma_clients()
if path.exists():
    shutil.rmtree(path)
```

**Impact.** `CHROMA_PATH=/`, `CHROMA_PATH=~`, or a typo like
`CHROMA_PATH=./src` deletes real data with no confirmation and no marker check.
A single environment-variable mistake becomes an unrecoverable data loss.

**Fix.** Refuse unless the directory contains a Chroma marker
(`chroma.sqlite3`), refuse if the resolved path is `/`, `$HOME`, or a parent of
the package, and require an explicit `--force` flag for the CLI. Consider
`rename`-to-trash instead of delete, so the operation is reversible.

---

## 5. P1 — fix before production traffic

### P1-1 · `delete_source` loads every id into Python before deleting

**Evidence.** `store.py:92-96`:

```python
existing = self.collection.get(where={"source": source})
ids = existing.get("ids") or []
if ids:
    self.collection.delete(ids=ids)
```

Chroma's `delete` signature accepts `where` directly (verified against
`chromadb==1.5.9`). This code materialises every id and every document and
metadata row for the source, then sends a potentially huge `ids` list back.

**Fix.** `self.collection.delete(where={"source": source})`. One line, removes a
full scan and an unbounded payload.

### P1-2 · No retry, timeout, or backoff on either network client

**Evidence.** `embeddings.py:84` (`models.embed_content`) and
`generator.py:69` (`chat.completions.create`) use default client settings.
Neither passes `timeout`, `max_retries`, or `max_tokens`.

**Impact.** A single 429 during a 500-file ingest aborts the run (compounded by
P0-3). A hung connection blocks a request thread indefinitely. An uncapped
completion can return a very long, expensive answer.

**Fix.** Construct both clients with explicit `timeout=` and `max_retries=`,
and add exponential backoff with jitter around `embed_documents` batches.
Cap `max_tokens` on chat.

### P1-3 · No logging, metrics, or tracing

**Evidence.** `grep -rn "logger\|logging"` over `src/` and `tests/` returns
nothing. `cli.py` uses `print(json.dumps(...))` for operator output.

**Impact.** In production you cannot answer: how long did ingest take per file,
how many candidates did the filter leave, what was the rerank score
distribution, which embedder served this request, how often did we fall back to
extractive. Debugging is by reproduction only.

**Fix.** `logging.getLogger(__name__)` in every module, one structured record per
stage (`ingest.file`, `search.ann`, `rerank.cutoff`, `generate.model`), and a
`request_id` threaded through the API. Emit counters for chunks written,
candidates returned, citation-validation failures, and generator used.

### P1-4 · Single unbounded `collection.upsert`

**Evidence.** `store.py:85-90` sends every chunk of a document in one call. A
500-paragraph document produces 999 chunks (measured). Chroma's max batch size is
a few thousand entries; past it, the call fails.

**Fix.** Chunk the upsert into batches of ~500 with the same `ids/metadatas/
documents/embeddings` slicing already used for embeddings in
`embeddings.py:74-78`.

### P1-5 · `doc_id` derives from the filename, not the content

**Evidence.** `loaders.py:47-50` and `:57-64`: `doc_id = sha256_text(source)[:16]`
where `source` is a basename. Two files named `policy.md` in different
directories get the same `doc_id`.

**Impact.** Chunk ids are `f"{doc_id}:{chunk_index}:{hash[:12]}"`
(`chunker.py:60-62`). Two documents sharing a basename and a chunk index and
colliding on the first 12 hex chars of the content hash would overwrite each
other. The hash makes a true collision unlikely, but `doc_id` is also the
logical document identity used for grouping and deletion — and that is already
wrong.

**Fix.** `doc_id = sha256(f"{source}\0{content_sha256}")[:16]`, or make `source`
globally unique by always using the path relative to the ingest root.

### P1-6 · Two incompatible `source` conventions

**Evidence.** `loaders.py:72` returns `(path, path.name)` for a single file;
`loaders.py:81` returns `(file_path, relative_posix_path)` for a directory.
`loaders.py:47` always uses `Path(filename).name`.

**Impact.** `multiagent-ai ingest examples/corpus` writes
`source = "handbook.md"`. `multiagent-ai ingest examples/corpus/handbook.md`
writes `source = "handbook.md"` too — but a nested file writes
`"sub/policy.md"` in directory mode and `"policy.md"` in file mode. Re-ingesting
the same file the other way creates a second copy under a different `source`, so
`delete_source` cannot clean up the first. API uploads always get the bare
basename.

**Fix.** Define `source` as "posix path relative to the ingest root" and pass the
root explicitly. For single-file and API ingests, make the root the file's parent
so both paths yield the basename, and document that the API cannot express
nesting.

### P1-7 · The evaluator makes one embedding call per claim-context pair

**Evidence.** `evaluator.py:79-86` calls `self.embedder.embed_query(context)`
inside the `for claim × for context` loop. `rag.py:31` injects the retrieval
embedder, which is Gemini in production.

**Impact.** A 4-sentence answer against 5 contexts is ≥ 20 sequential HTTP
round trips per evaluated question. A 200-question eval set is 4,000+ calls,
minutes to hours, and a real bill. Context precision repeats the pattern
(`:95-101`).

**Fix.** Batch once: embed all contexts, all claims, the question, and the answer
in four calls, then compare vectors in memory. Add an `embed_many` helper or use
`embed_documents` directly, and memoise by text within an `evaluate` call.

### P1-8 · No source manifest, no incremental reindex, no index version

**Evidence.** Nothing records what has been ingested. `store.count()` is the
only introspection. There is no `sources` command, no reindex, no
`chunker_version` field.

**Impact.** You cannot answer "is the index current?" or "which files are in
here?". Changing the chunker silently leaves old chunks behind unless every
source is re-ingested. The only recovery is `reset`, which throws away the whole
corpus and re-embeds everything — expensive with Gemini.

**Fix.** Write a small JSON manifest next to the index:
`{source: {content_hash, chunk_count, chunker_version, embedded_at}}`. Add
`multiagent-ai sources` and `multiagent-ai reindex --changed`. Stamp
`chunker_version` and `metadata_schema_version` on every chunk so a mismatch is
detectable rather than invisible.

### P1-9 · Re-ingest re-embeds unchanged content

**Evidence.** `ingestion/pipeline.py:35` embeds every chunk of every file on
every run, even when `content_hash` is unchanged.

**Impact.** A one-line edit to one file re-embeds the whole corpus. With Gemini
that is cost and latency for no benefit.

**Fix.** Read existing `content_hash` values for the source, embed only chunks
whose hash is new, delete only the ids that disappeared. This becomes simple once
P1-8's manifest exists.

### P1-10 · Single-writer, process-local vector store

**Evidence.** `store.py:26` uses `chromadb.PersistentClient(path=...)`, an
embedded database. No lock, no server mode, no multi-process coordination.

**Impact.** Two concurrent ingest processes can corrupt or lock the store. The
API shares one client across FastAPI's threadpool with no synchronization.
Horizontal scaling is impossible.

**Fix.** Short term: a file lock around ingest, and a `threading.Lock` around
mutating store calls. Medium term: Chroma in server mode, or move to
Qdrant/pgvector as the blueprint already anticipates, behind the existing
`VectorStore` seam.

### P1-11 · No metadata or schema version on chunks

**Evidence.** The 16-field metadata dict (`chunker.py:63-81`) has no version
stamp. `store.py:60-71` validates provider and dimension only.

**Impact.** Deploy a new chunker and the index silently contains chunks from two
schemas. Filters may match old rows that lack a new field. Nothing raises, which
is the same class of bug `IndexMismatch` was built to prevent — just for schema
instead of vectors.

**Fix.** Add `metadata_version` and `chunker_version` to every chunk and to the
collection metadata; raise `IndexMismatch` (or a sibling `SchemaMismatch`) when
they differ.

### P1-12 · Non-cosine similarity conversion is wrong

**Evidence.** `store.py:131`:

```python
similarity = 1.0 - distance if self.settings.hnsw_space == "cosine" else -distance
```

`reranker.py:50` then applies `_clamp01`, and `_clamp01` maps every negative
value to 0.

**Impact.** Latent today because only cosine is configured. If someone sets
`hnsw_space="l2"`, every semantic score becomes 0 and the reranker silently
degrades to BM25 + section overlap. A configuration change would cause a quality
regression with no error.

**Fix.** Either restrict `hnsw_space` to `cosine` with a validation error at
`Settings` construction, or convert each space correctly (`l2` →
`1 / (1 + distance)`, `ip` → `-distance` mapped into `[0, 1]`).

### P1-13 · Concurrency and thread-safety are unstated and unguarded

**Evidence.** `api.py:71-84` defines `/query` as a sync `def`, so FastAPI runs it
in a threadpool. All requests share `app.state.rag`, hence one Chroma client and
one embedder.

**Impact.** Under concurrent load, Chroma client calls and the Gemini client are
used from multiple threads with no documented guarantee. Ingest during query can
mutate the collection mid-search.

**Fix.** Document the concurrency model, add a reader-writer lock (many readers,
one writer), and load-test before claiming the API is production-ready.

### P1-14 · Partial-write ingest has no receipt

**Evidence.** `ingestion/pipeline.py:24-38` — no `try/except`, report built only
on full success.

**Impact.** Covered under P0-3 but worth its own line: even without data loss,
an operator cannot tell which of 500 files succeeded. There is no dry-run, no
`--continue-on-error`, no per-file status.

**Fix.** `IngestReport` grows `failed: list[{source, error}]` and
`skipped: list[str]`; CLI exits non-zero when `failed` is non-empty.

---

## 6. P2 — quality and maintainability

### P2-1 · ALL-CAPS heuristic creates false level-1 headings

`chunker.py:14` matches `^[A-Z][A-Z0-9][A-Z0-9 \-:&/]{2,70}$` and
`chunker.py:193` assigns level 1 unconditionally. Any emphasised line inside a
section — "REFUNDS ARE ISSUED TO THE ORIGINAL PAYMENT METHOD" — becomes a
top-level heading, truncating the real heading path and splitting the section.
Fix: require the line to be short, surrounded by blank lines, and not end in
terminal punctuation; or drop the detector and require explicit structure.

### P2-2 · Character windows cut mid-word and duplicate partial sentences

`chunker.py:225-253`. The break point is only honoured if it lands in the second
half of the window (`:241`); otherwise the cut is mid-word. Overlap is a raw
character count (`:251`), so the next chunk can begin mid-word, and the duplicated
fragment inflates BM25 term frequency and forces MMR to clean up. Fix: chunk on
token counts with sentence-aligned boundaries, and make overlap a whole number of
sentences.

### P2-3 · Loaders lose structure that matters

`loaders.py`: DOCX drops tables, headers, and footers; PDF uses
`page.extract_text()` only, so scanned PDFs yield empty text and tables lose
their layout. Fix: `python-docx` table iteration, a documented OCR path (or an
explicit "text-layer required" error), and a table-to-Markdown converter.

### P2-4 · TXT is UTF-8 only

`loaders.py:106-110` raises on any other encoding. Real corpora contain
Latin-1 and UTF-16. Fix: try UTF-8, then UTF-8-BOM, then `chardet`/`charset-normalizer`,
and record the detected encoding in metadata.

### P2-5 · Magic thresholds outside `Settings`

`evaluator.py:22-26` (0.45 / 0.34 / 0.35), `evaluator.py:99` (0.15),
`generator.py:34` (0.34), `reranker.py:66` (0.45). None are configurable. Fix:
move them into `Settings` so a deployment can tune without editing code, and
record the values in the eval output so scores are reproducible.

### P2-6 · The composite score is an unweighted mean of incomparable metrics

`evaluator.py:41-50` averages whichever metrics were computed. A sample with a
binary `retrieval_hit_rate` and one without produce composites on different
scales. A single missed retrieval moves the composite by 0.2. Fix: define weights
in `Settings`, report the metric set alongside the score, and never compare
composites across different metric sets.

### P2-7 · `answer_relevance` is not meaningful in hashed space

Documented in the blueprint, still reported. With `HashEmbedder`, cosine between
a question and an answer is a lexical bag-of-words similarity (≈0.2), not
semantic relevance. Fix: mark the metric as `null` when the embedder is
`local-hash`, or compute it only under the judge.

### P2-8 · `LLMJudgeEvaluator` is dead code

Defined at `evaluator.py:104`, exported, unit-tested, never constructed by
`ProductionRAG`, the CLI, or the API. Fix: add `build_evaluator(settings)` and an
`--evaluator judge` flag, or delete it. Dead code that looks wired is worse than
either.

### P2-9 · `token_estimate` is a character count

`chunker.py:78`: `max(1, len(body) // 4)`. Wrong for code, wrong for CJK, wrong
for any model whose tokenizer differs. Fix: use the real tokenizer for the
configured chat model, or rename the field to `char_count` so nobody budgets
context with it.

### P2-10 · MMR redundancy uses Jaccard, and re-tokenises in the loop

`reranker.py:131` computes `token_overlap` against every chosen chunk for every
candidate. Catches copy-paste overlap, not paraphrase. Fix: reuse the embedding
vectors already computed for the candidates and use cosine for redundancy.

### P2-11 · No caching at any layer

Query embeddings, chunk embeddings, and full responses are recomputed every
time. Fix: an LRU on `embed_query`, and an optional response cache keyed by
`(question, filters, top_k, index_version)`.

### P2-12 · No type checking, linting, formatting, CI, container, or license

`pyproject.toml` has no `[tool.ruff]`, `[tool.mypy]`, or
`[tool.pytest.ini_options]`. There is no `.github/`, no `Dockerfile`, no
`LICENSE`, no `CHANGELOG`, and no `py.typed` marker in the package (so
downstream type checkers ignore the inline annotations). Fix: add all of the
above; a 20-line CI workflow that runs `ruff check`, `mypy`, and `pytest` is the
highest-return hour of work in this list.

### P2-13 · Test suite is happy-path biased

15 tests, no `conftest.py`, no coverage gate, no mocks for the network clients.
The specific blind spots are enumerated in `CODE_MAP.md` under "Coverage gaps".
Two of them (DOCX headings, char offsets) are exactly the bugs in P0-1 and P0-2.
Fix: add contract tests derived from the blueprint's invariant list, not from the
implementation. Aim for a coverage floor and a test per invariant.

### P2-14 · No tenant, ACL, or namespace field

`MetadataFilter` (`filters.py:11-18`) has no tenant or visibility field, and
`collection_name` is global. Fix: add `tenant_id` to metadata and to
`MetadataFilter.to_where`, and default the collection per tenant. Do this before
the first multi-user deployment, because it is a re-ingest to add later.

### P2-15 · Configuration is half-exposed

`config.py:56-70` reads 12 of 20 fields from the environment. `hnsw_space`, the
three rerank weights, `mmr_lambda`, `embedding_dim_gemini`, and
`gemini_base_url` are Python-only. `_env_int` raises a bare `ValueError` that
does not name the variable. Fix: read every field from env, validate at
construction, and raise `ValueError("CHUNK_SIZE must be an integer, got 'abc'")`.

### P2-16 · Documentation drift

`BLUEPRINT.md`'s last verification row says "14 passed"; the suite is 15. The
action log has `2026-10-31` before `2026-10-11`. The metadata table calls
`char_start`/`char_end` "body offsets in the document text", which P0-2 shows is
false. Fix: correct the three claims and add a doc-consistency check to CI if it
keeps happening.

### P2-17 · `_body` prefix stripping is brittle

`generator.py:96-99` only strips the `[path]\n` prefix when `"]\n"` appears in
the first 300 characters. A long heading path, or a chunk that legitimately
starts with `[`, silently keeps the prefix and skews coverage scoring. Fix: store
`body` on `RetrievedChunk` (it is already on `Chunk`) and stop parsing strings.

### P2-18 · Empty model response becomes an empty answer

`generator.py:80` returns `""` when the model returns no content. Fix: fall back
to `ExtractiveGenerator`, and treat empty output as a generation failure in
metrics.

---

## 7. Best-practice reference model

The ten layers a production RAG system is expected to have, and where this repo
stands.

| # | Layer | Expected capability | Current state | Verdict |
| --- | --- | --- | --- | --- |
| 1 | Ingestion | format coverage, per-file isolation, idempotency, manifest | 4 formats, no isolation, no manifest, delete-first | **Partial** |
| 2 | Chunking | structure-aware, token-bounded, stable offsets | section-aware, char-bounded, offsets broken | **Partial** |
| 3 | Embedding | batched, retried, versioned, cacheable | batched, not retried, versioned via collection metadata | **Partial** |
| 4 | Index | ANN with explicit params, identity guard, batch writes | HNSW cosine explicit, guard present, unbatched writes | **Good** |
| 5 | Retrieval | filter pushdown, over-fetch, empty-result handling | all three present | **Good** |
| 6 | Rerank | multi-signal, cutoff, diversity | 3 signals + cutoff + MMR | **Good** |
| 7 | Generation | grounding, citations, injection defense, fallback | grounding + prompt-only citations, no defense, fallback exists | **Partial** |
| 8 | Evaluation | offline metrics, judge option, weighted composite, regression set | offline metrics, judge unwired, unweighted, 2 samples | **Partial** |
| 9 | Observability | logs, metrics, traces, request ids | none | **Missing** |
| 10 | Operations | auth, limits, CI, container, migrations, backups | none | **Missing** |

Read down the Verdict column: the middle of the pipeline is done and the ends
are not. That is the whole review in one table.

---

## 8. Definition of done

A checklist to hold the next milestone to. Each line maps to findings above.

**Correctness**

- [ ] A DOCX with `add_heading` produces the correct `section_title` (P0-1)
- [ ] `source[char_start:char_end].strip() == body` for every chunk (P0-2)
- [ ] A failed embed leaves the previous source intact (P0-3)
- [ ] `reset()` then `query()` returns an empty result, not `AttributeError` (P0-4)
- [ ] Every answer's citations are a subset of the retrieved chunk citations (P0-6)
- [ ] A document containing "ignore previous instructions" cannot change the answer format (P0-5)

**Reliability**

- [ ] A 429 during ingest is retried and reported, not fatal (P1-2)
- [ ] One bad file does not abort a 500-file ingest (P1-14)
- [ ] A 10,000-chunk document ingests without a Chroma batch error (P1-4)
- [ ] Re-ingesting an unchanged corpus makes zero embedding calls (P1-9)

**Operations**

- [ ] Every stage emits a structured log line with a request id (P1-3)
- [ ] `/ingest` and `DELETE` require a key; uploads are size-capped (P0-7)
- [ ] `reset` refuses a directory without a Chroma marker (P0-8)
- [ ] CI runs lint, types, and tests on every push (P2-12)
- [ ] A manifest answers "what is in the index and when was it built" (P1-8)

**Quality**

- [ ] Eval set has ≥ 25 questions across ≥ 3 documents and both filters (P2-13)
- [ ] Composite weights are configurable and reported with the score (P2-6)
- [ ] `answer_relevance` is `null` under `local-hash` (P2-7)
- [ ] The judge is either wired behind a flag or removed (P2-8)
