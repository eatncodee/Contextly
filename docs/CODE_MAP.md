# Code map

A file-by-file inventory of commit `65d0d2c`. Every public symbol, its
signature, who calls it, and what it is allowed to touch. Use this as the index
when `ARCHITECTURE.md` tells you *what* happens and you need to know *where*.

> **Historical snapshot:** All paths, signatures, and totals below refer to
> commit `65d0d2c` before the package was renamed and reorganized. Current code
> is under `src/contextly/`; use the source tree and `docs/BLUEPRINT.md` for
> current paths.

Totals: **2,286 lines** across 26 Python files — 1,887 in `src/`, 399 in
`tests/`. 38 files tracked at the reviewed commit; this documentation set adds
five more.

---

## Tree

```
.
├── AGENTS.md                    agent rules, invariants, layout, commands
├── SKILLS.md                    three workflows: ingest, generate, evaluate
├── README.md                    setup, usage, index summary
├── pyproject.toml               project metadata, deps, console script
├── uv.lock                      resolved dependency lock
├── .python-version              3.14
├── .env.example                 every supported env var
├── .gitignore                   ignores .venv, chroma_db, .env, caches
├── .cursor/rules/
│   └── follow-agents.mdc        always-apply rule pointing at AGENTS.md
├── docs/
│   ├── BLUEPRINT.md             normative design record + action log
│   ├── README.md                docs index (this set)
│   ├── ARCHITECTURE.md          diagrams and data flow
│   ├── CODE_MAP.md              this file
│   ├── PRODUCTION_READINESS.md  gap analysis
│   └── ROADMAP.md               build-next plan
├── examples/
│   ├── corpus/handbook.md       3 sections: refund, remote, travel
│   └── eval_set.json            2 questions with ground truth + section
├── src/multiagent_ai/
│   ├── __init__.py              re-exports + console entry `main`
│   ├── config.py                Settings dataclass, env parsing
│   ├── models.py                9 dataclasses, zero logic
│   ├── textutil.py              tokenize, coverage, sentences, cosine
│   ├── rag.py                   ProductionRAG facade
│   ├── cli.py                   argparse CLI, 6 subcommands
│   ├── api.py                   FastAPI app, 5 routes
│   ├── ingestion/
│   │   ├── __init__.py          re-exports
│   │   ├── loaders.py           pdf/docx/txt/md → LoadedDocument
│   │   ├── chunker.py           sections → Chunk[]
│   │   └── pipeline.py          ingest_path orchestration
│   ├── indexing/
│   │   ├── __init__.py          re-exports
│   │   ├── embeddings.py        Embedder protocol, Hash, Gemini
│   │   ├── filters.py           MetadataFilter → Chroma where
│   │   └── store.py             VectorStore over Chroma HNSW
│   ├── generation/
│   │   ├── __init__.py          re-export answer_question
│   │   ├── reranker.py          HybridReranker + MMR
│   │   ├── generator.py         Gemini + extractive
│   │   └── pipeline.py          answer_question orchestration
│   └── evaluation/
│       ├── __init__.py          re-exports
│       └── evaluator.py         HeuristicEvaluator + LLMJudgeEvaluator
└── tests/
    ├── test_chunker.py          5 tests
    ├── test_pipeline.py         4 tests (end-to-end + HTTP + reset)
    ├── test_filters_and_rerank.py  3 tests
    ├── test_evaluator.py        2 tests
    └── test_pdf_loader.py       1 test
```

---

## Leaf modules

### `src/multiagent_ai/models.py` — 86 lines

Zero imports outside `dataclasses`. This is the shared vocabulary; it must stay
dependency-free or every module inherits the dependency.

| Symbol | Kind | Fields / signature |
| --- | --- | --- |
| `Page` | dataclass | `number: int`, `text: str` |
| `LoadedDocument` | dataclass | `source`, `doc_id`, `file_type`, `pages: list[Page]`; `.text` property joins page text with `\n` |
| `Chunk` | dataclass | `id`, `text` (with `[path]` prefix), `body` (without), `metadata: dict` |
| `RetrievedChunk` | dataclass | `id`, `text`, `metadata`, `score`, `rerank_score: float \| None`; `.citation` → `"{source} \| {section_path} \| {chunk_index}"` |
| `IngestReport` | dataclass | `sources`, `chunks_written`, `embedding_provider` |
| `GenerationResult` | dataclass | `question`, `answer`, `chunks`, `filters`, `generator` |
| `EvalSample` | dataclass | question/answer/contexts/ground_truth/relevant+retrieved chunk ids/relevant_section/retrieved_sections |
| `EvalReport` | dataclass | 5 metrics (2 optional) + `composite` + `notes` |

`Chunk.text` vs `Chunk.body` is the most important distinction in the file.
`text` is what gets embedded and stored; `body` is what offsets and the
extractive generator use.

### `src/multiagent_ai/textutil.py` — 107 lines

Stdlib only (`hashlib`, `re`). Shared by chunking, reranking, generation, and
evaluation — so a change here moves four subsystems at once.

| Symbol | Signature | Notes |
| --- | --- | --- |
| `tokenize` | `(text) -> list[str]` | `[a-z0-9]+` on lowercased text; drops punctuation entirely |
| `content_tokens` | `(text) -> list[str]` | `tokenize` minus a 44-word stopword set, minus 1-char tokens |
| `query_coverage` | `(query, text) -> float` | `|query_terms ∩ text_terms| / |query_terms|` |
| `sentences` | `(text) -> list[str]` | split on `(?<=[.!?])\s+`; no abbreviation handling |
| `sha256_text` | `(text) -> str` | hex digest |
| `token_overlap` | `(left, right) -> float` | Jaccard over `tokenize` |
| `cosine` | `(left, right) -> float` | pure-Python dot product; returns 0 on length mismatch |

The stopword set is inline and English-only. `tokenize` is ASCII-only, so
non-Latin text collapses to very few tokens — a real limitation for any
non-English corpus.

### `src/multiagent_ai/config.py` — 75 lines

| Symbol | Signature |
| --- | --- |
| `_env_int` | `(name, default) -> int` — raises bare `ValueError` on bad input |
| `Settings` | frozen dataclass, 20 fields |
| `Settings.from_env` | `classmethod () -> Settings` |
| `Settings.resolved_embedding_provider` | `() -> str` — `auto` → `gemini`/`local-hash` |

`load_dotenv()` runs at module import (line 11). Consequence: importing
`multiagent_ai` mutates `os.environ` and freezes configuration before the caller
can set anything. Tests work around it by constructing `Settings` directly.

---

## Ingestion

### `ingestion/loaders.py` — 110 lines

| Symbol | Signature | Behavior |
| --- | --- | --- |
| `SUPPORTED` | `set[str]` | `.pdf .docx .txt .md .markdown` |
| `UnsupportedFileType` | `ValueError` subclass | raised for unknown suffixes |
| `file_type_for` | `(path: Path) -> str` | maps `.markdown` → `md`, validates against `SUPPORTED` |
| `load_bytes` | `(filename, content) -> LoadedDocument` | dispatches on suffix; `source = Path(filename).name` |
| `load_document` | `(path, source=None) -> LoadedDocument` | reads bytes, delegates to `load_bytes`, overrides `source` |
| `load_path` | `(path) -> list[tuple[Path, str]]` | file → `[(path, path.name)]`; dir → recursive, sorted, `source` = posix relative path |
| `_pdf_pages` | `(content) -> list[Page]` | one page per PDF page via `pypdf`; empty PDF → one empty page |
| `_docx_text` | `(content) -> str` | joins `document.paragraphs` with `\n`; **drops tables, headers, footers** |
| `_txt_text` | `(content) -> str` | UTF-8 only; `UnicodeDecodeError` → `ValueError` |

Two `source` conventions coexist: `load_path` on a directory yields
`sub/dir/file.md`, while on a single file it yields `file.md`, and
`load_bytes` always yields the bare basename. This is the root of P1-6.

`doc_id` is `sha256(source)[:16]` (lines 50, 61) — derived from the *name*, not
the content. Two different files named `policy.md` in different folders share a
`doc_id`. See P1-5.

**The DOCX gap.** `python-docx` exposes `add_heading()` as a paragraph whose
style is `Heading 1`; the text carries no `#` marker. `_docx_text` flattens it
to a plain line, so the chunker's Markdown detector never fires, and because
`_docx_text` joins paragraphs without blank lines the numbered-heading detector
fails too. Verified output for a DOCX with `add_heading("Refund Policy", 1)`:

```
DOCX text:          'Refund Policy\nCustomers may request a refund within 30 days.'
chunk section_title: 'Document'     ← expected 'Refund Policy'
chunk section_level: 0              ← expected 1
```

Section-aware chunking silently degrades to whole-document chunking for every
DOCX. This is P0-1.

### `ingestion/chunker.py` — 253 lines

The largest and most intricate module. Pure functions, no I/O.

| Symbol | Signature | Notes |
| --- | --- | --- |
| `_Section` | dataclass | `title, level, path, body, char_start, page_start, page_end` |
| `_Heading` | dataclass | `level, title` |
| `chunk_document` | `(document, chunk_size=800, chunk_overlap=120, ingested_at=None) -> list[Chunk]` | validates size/overlap, loops sections, builds ids + metadata |
| `_sections` | `(document) -> list[_Section]` | line scanner with a heading stack and a `flush()` closure |
| `_marked_text` | `(document) -> str` | inserts `@@PAGE:n@@` between pages |
| `_heading_at` | `(lines, index) -> _Heading \| None` | four detectors, in priority order |
| `_section_keys` | `(path) -> list[str]` | lowercase, de-duplicated heading list for `section_titles` |
| `_followed_by_blank` | `(lines, index) -> bool` | guard for numbered headings |
| `_is_underline` | `(line) -> bool` | `≥3` of `=` or `-` |
| `_looks_like_title` | `(text) -> bool` | ≤12 words, ≤80 chars, no trailing `.,;` |
| `_split_section` | `(text, size, overlap) -> list[(piece, start, end)]` | window + sentence/paragraph break + overlap |

Constants: `_MARKDOWN`, `_NUMBERED`, `_ALL_CAPS`, `_PAGE` regexes at lines
12–15.

Control flow worth knowing:

- `flush()` (line 103) reads `current_title`/`current_path` from the enclosing
  scope but only declares `buffer`, `section_start`, `page_start`, `page_end` as
  `nonlocal`. That is correct: it is called *before* the heading stack is
  updated, so the flushed section keeps the old title.
- `char_cursor` advances only on non-blank body lines (`line 162`), which is why
  `char_start`/`char_end` do not index the source document. See P0-2.
- `_split_section` only honours a break point if it lands in the second half of
  the window (`break_at >= chunk_size // 2`, line 241). Otherwise it cuts
  mid-word.
- Overlap is `chunk_overlap` characters, applied by moving `start` back
  (`line 251`), which can duplicate a partial word and a partial sentence.

### `ingestion/pipeline.py` — 43 lines

Single function, the whole of phase 1.

```python
ingest_path(path, store, embedder, chunk_size, chunk_overlap) -> IngestReport
```

Order per file: `load_document` → `chunk_document` → `store.delete_source` →
`embedder.embed_documents` → `store.upsert`.

The delete-before-embed order is the data-loss window in P0-3. There is no
`try/except` per file, so one failure aborts the batch and discards the report.

---

## Indexing

### `indexing/embeddings.py` — 113 lines

| Symbol | Kind | Details |
| --- | --- | --- |
| `Embedder` | `Protocol` | `name: str`, `dim: int`, `embed_documents`, `embed_query` |
| `HashEmbedder` | class | `name="local-hash"`, `dim=384`; signed feature hashing over unigrams + bigrams |
| `GeminiEmbedder` | class | `name="gemini"`, `dim` from settings (768); batches of 64 |
| `build_embedder` | function | `(settings) -> Embedder`; raises on unknown provider |
| `_normalize` | function | L2 normalize; zero vector passes through |

`HashEmbedder._embed` hashes each feature with SHA-256, takes the first 4 bytes
as an index and byte 4 as a sign. Deterministic across processes and machines,
which is why tests can assert on it.

`GeminiEmbedder._embed_batch` asserts the returned width equals `self.dim` and
raises otherwise. Good guard. No retry, no timeout, no token-count guard.

### `indexing/filters.py` — 104 lines

| Symbol | Kind | Details |
| --- | --- | --- |
| `MetadataFilter` | frozen dataclass | `source: str \| list[str] \| None`, `file_type`, `section`, `section_level_max`, `page_min`, `page_max` |
| `.is_empty()` | method | `to_where() is None` |
| `.to_where()` | method | builds `$and` list of Chroma clauses, or a single clause, or `None` |
| `.as_dict()` | method | flat dict for echoing back in responses |
| `parse_filter_expression` | function | `"source:a.md file_type:md"` → `MetadataFilter` |

Mapping table:

| Field | Chroma clause |
| --- | --- |
| `source` (str) | `{"source": value}` |
| `source` (list) | `{"source": {"$in": [...]}}` |
| `file_type` | `{"file_type": value}` |
| `section` | `{"section_titles": {"$contains": value.lower()}}` |
| `section_level_max` | `{"section_level": {"$lte": n}}` |
| `page_min` | `{"page_start": {"$gte": n}}` |
| `page_max` | `{"page_end": {"$lte": n}}` |

The `section` filter is membership in a list, not a substring match. `"Refund"`
does not match `"refund policy"`. That is deliberate and documented; it is also
a common source of confusion, so it belongs in any user-facing docs.

`parse_filter_expression` silently ignores unknown keys and raises bare
`ValueError` on `page_min:abc`.

### `indexing/store.py` — 158 lines

The only module that talks to Chroma.

| Symbol | Kind | Details |
| --- | --- | --- |
| `IndexMismatch` | `RuntimeError` subclass | provider or dimension drift |
| `VectorStore` | class | owns `client` and `collection` |
| `.__init__(settings, embedder)` | | mkdir the path, open `PersistentClient`, open/create collection |
| `._index_metadata()` | | `hnsw:*` + `ann_*` + provider + dim |
| `._collection_names()` | | tolerates both `str` and object returns from Chroma |
| `._open_collection()` | | create if absent, else validate provider and dim |
| `.index_metadata()` | | read-back copy for `stats` and tests |
| `.count()` | | `int(collection.count())` |
| `.upsert(chunks, embeddings)` | | length check, single `collection.upsert` |
| `.delete_source(source)` | | `get(where)` then `delete(ids)` |
| `.reset()` | | null the client, clear Chroma's shared cache, `rmtree` |
| `.search(query, filters, candidate_k)` | | embed, `query`, convert distance → similarity |
| `_release_chroma_clients()` | function | reaches into `chromadb.api.*` to clear the process-wide client cache |

`.search` clamps `n_results` to the collection count, not the filtered count. A
filter that matches nothing returns `[]` without error (verified). The distance
conversion is `1 - distance` only when `hnsw_space == "cosine"`; otherwise it
returns `-distance`, which is monotonic but not a similarity in `[0, 1]` and
gets clamped to 0 by the reranker. Only cosine is supported today, so this is a
latent trap rather than an active bug.

`.reset()` is the destructive one: `shutil.rmtree(Path(settings.chroma_path).resolve())`
with no guard against a misconfigured path and no check that the directory looks
like a Chroma store. See P0-8.

---

## Generation

### `generation/reranker.py` — 137 lines

| Symbol | Kind | Details |
| --- | --- | --- |
| `HybridReranker` | class | weights 0.60/0.30/0.10, `mmr_lambda=0.7`, `k1=1.5`, `b=0.75` |
| `.rerank(query, hits, top_k)` | | BM25 → minmax → weighted sum → sort → cutoff → MMR |
| `._bm25(query, documents)` | | classic BM25 over the candidate set only |
| `_minmax` | function | maps to `[0, 1]`; all-equal → all zeros |
| `_clamp01` | function | clamps to `[0, 1]` |
| `_relative_cutoff(hits, ratio)` | function | keeps hits ≥ `best * ratio`; always keeps at least one |
| `_mmr(hits, top_k, lambda_mult)` | function | greedy selection; redundancy = max Jaccard vs chosen |

Two things a reader should notice:

1. `_minmax` returns all zeros when every BM25 score is equal. If no query term
   appears in any candidate, the lexical signal contributes nothing rather than
   penalising, which is the right behaviour.
2. MMR's redundancy term is `token_overlap` (Jaccard over tokens), not embedding
   cosine. It is cheap and catches copy-paste overlap, but it will not catch
   paraphrase. It also re-tokenises the same texts inside the selection loop,
   making it `O(top_k · candidates)` tokenisations.

### `generation/generator.py` — 106 lines

| Symbol | Kind | Details |
| --- | --- | --- |
| `_SYSTEM` | str | 5 rules: only chunk facts, cite `[source \| section_path \| chunk_index]`, admit ignorance, no outside knowledge, be direct |
| `ExtractiveGenerator` | class | `name="extractive"`; ranks sentences by query coverage, keeps top 3, attaches citations |
| `GeminiGenerator` | class | `name="gemini"`; `OpenAI` client against Google's OpenAI-compatible endpoint, `temperature=0.2` |
| `build_generator` | function | key → Gemini, else extractive |
| `_cite` | function | inserts ` [citation]` before the terminal punctuation |
| `_body` | function | strips the `[path]\n` prefix if present in the first 300 chars |
| `_format_context` | function | one `[citation]\ntext` block per chunk, joined by blank lines |

The extractive path is the one the tests exercise. It requires
`query_coverage(question, sentence) >= 0.34`, i.e. at least a third of the
question's content words must appear in the sentence. That threshold is what
stopped the "remote work sentence inside a refund answer" bug.

The Gemini path does **not** validate that the response cites a chunk that was
actually retrieved, and does not retry, cap tokens, or set a timeout. Chunk text
is interpolated into the user message, so a document that contains instructions
is an injection vector. See P0-5 and P0-6.

### `generation/pipeline.py` — 31 lines

```python
answer_question(question, store, reranker, generator, filters=None, top_k=5, candidate_k=20)
```

Four steps, no branching, no caching: `store.search` → `reranker.rerank` →
`generator.generate` → build `GenerationResult`. `filters.as_dict()` is echoed
into the result so callers can see what was applied.

---

## Evaluation

### `evaluation/evaluator.py` — 160 lines

| Symbol | Kind | Details |
| --- | --- | --- |
| `HeuristicEvaluator` | class | thresholds: `support_cosine=0.45`, `support_overlap=0.34`, `precision_cosine=0.35` |
| `.evaluate(sample)` | | computes 5 metrics, mean of the computed ones |
| `._faithfulness(answer, contexts)` | | fraction of answer sentences that are supported |
| `._coverage(reference, contexts)` | | same shape, used for context recall |
| `._is_supported(claim, contexts)` | | `token_overlap ≥ 0.34` **or** `cosine ≥ 0.45` |
| `._similarity(left, right)` | | clamped cosine |
| `._context_precision(question, contexts)` | | fraction of contexts with `cosine ≥ 0.35` or `token_overlap ≥ 0.15` |
| `LLMJudgeEvaluator` | class | takes a `complete(prompt) -> str` callable; requires JSON |
| `.evaluate(sample)` | | parses 4 scores, ignores `retrieval_hit_rate` from the model |
| `_hit_rate(sample)` | function | `1.0`/`0.0` from chunk ids first, then section substring; `None` when no expectation |
| `_extract_json(raw)` | function | slices between first `{` and last `}`; raises if absent |

`_is_supported` calls `self.embedder.embed_query(context)` inside the
claim × context loop. With `HashEmbedder` that is microseconds. With
`GeminiEmbedder` it is one network round trip per pair — for a 4-sentence
answer against 5 contexts, 20+ calls per evaluated question.

`LLMJudgeEvaluator` is defined, exported from `evaluation/__init__.py`, and
tested, but **never constructed by `ProductionRAG`, the CLI, or the API**. It is
the only dead code path in the repo.

---

## Edges

### `rag.py` — 86 lines

`ProductionRAG` is the composition root. `__init__` builds five collaborators:

```python
self.embedder  = build_embedder(settings)
self.store     = VectorStore(settings, self.embedder)
self.reranker  = HybridReranker(...)
self.generator = build_generator(settings)
self.evaluator = HeuristicEvaluator(self.embedder)
```

| Method | Delegates to |
| --- | --- |
| `reset()` | `store.reset()`, returns the path |
| `ingest(path)` | `ingest_path(...)` with settings' chunk size/overlap |
| `query(question, filters, top_k)` | `answer_question(...)` |
| `evaluate_result(result, ...)` | builds `EvalSample`, calls `HeuristicEvaluator` |
| `evaluate(sample)` | `HeuristicEvaluator` directly |

The `evaluator` is hard-wired to `HeuristicEvaluator` with the retrieval
embedder. There is no `build_evaluator` and no way to select the judge without
editing this class.

### `cli.py` — 148 lines

`main(argv=None)` builds one `ProductionRAG()` and dispatches on
`args.command`. Every branch prints `json.dumps(..., indent=2)` to stdout. No
logging, no exit codes beyond argparse's, no `--json` flag (JSON is the only
format).

The `query` branch merges `--filter` with the individual flags by constructing a
fresh `MetadataFilter`, preferring the explicit flag over the parsed expression
for each field. Multi-word sections must use `--section` because the expression
parser splits on whitespace.

### `api.py` — 134 lines

`create_app(settings=None, rag=None) -> FastAPI`. Accepts a pre-built `rag` so
`serve` reuses the CLI's instance. Routes are closures over `rag`; there is no
dependency-injection container.

`/ingest` writes the upload to a `TemporaryDirectory`, calls `rag.ingest(dest)`,
and lets the directory vanish. Because `load_path` on a single file uses
`path.name`, the resulting `source` is always the bare filename, regardless of
any client-supplied path. Clients cannot create nested `source` values through
the API.

### `__init__.py` — 12 lines

Re-exports `ProductionRAG` and `Settings`; defines `main()` which lazily imports
`cli.main`. The lazy import keeps `argparse` and `uvicorn` out of the import
path for library users. `pyproject.toml` maps the `multiagent-ai` console script
to `multiagent_ai:main`.

---

## Tests

15 tests, no `conftest.py`, no fixtures directory, no coverage configuration.

| File | Tests | Covers |
| --- | --- | --- |
| `test_chunker.py` | 5 | section isolation, in-section overlap, PDF page numbers, numbered + underline headings, numbered steps stay in body |
| `test_pipeline.py` | 4 | ingest→search→filter→eval, reset deletes index, DOCX load + `IndexMismatch`, HTTP ingest/query/health/400 |
| `test_filters_and_rerank.py` | 3 | `$and` composition, filter expression parsing, lexical tie-break in rerank |
| `test_evaluator.py` | 2 | faithful > invented, LLM judge JSON parsing |
| `test_pdf_loader.py` | 1 | hand-built minimal PDF keeps page text |

### Coverage gaps

| Area | Missing test |
| --- | --- |
| DOCX structure | no assertion that `add_heading` produces a `section_title` — which is exactly why P0-1 is invisible |
| `char_start`/`char_end` | no test asserts offsets index the source text — which is why P0-2 is invisible |
| Re-ingest atomicity | no test simulates an embedder failure mid-ingest |
| `reset` on a live object | no test calls `query` after `reset` |
| Chunker edge cases | no test for ALL-CAPS false positives, mid-word cuts, overlap correctness |
| Loaders | no test for TXT non-UTF-8, corrupt PDF, empty file, unsupported suffix via CLI |
| Filters | no test for invalid int in `parse_filter_expression`, empty `source=[]` |
| API | no test for `/evaluate`, `DELETE /documents/{source}`, oversized upload |
| Evaluator | no test for the judge's failure path (no JSON), no test for `_hit_rate` via chunk ids |
| Store | no test for `IndexMismatch` on provider drift (only dimension drift) |
| Generators | no test for `GeminiGenerator` at all; no mock of the chat client |
| Concurrency | none |

The pattern is clear: tests assert the happy path and the one bug that was
already fixed. They do not assert the *contracts* in the blueprint, which is how
two contract violations (P0-1, P0-2) survived a "verification" action-log entry.
