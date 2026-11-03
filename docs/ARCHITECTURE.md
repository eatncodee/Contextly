# Architecture

A description of the code that exists in this repository today, not the code
we want. Where the implementation departs from `BLUEPRINT.md`, the departure is
called out explicitly and linked to a finding in
[`PRODUCTION_READINESS.md`](./PRODUCTION_READINESS.md).

Verified against commit `65d0d2c`, 15 passing tests, Python 3.14.

> **Historical snapshot:** This architecture describes the pre-reorganization
> `multiagent_ai` package at commit `65d0d2c`. The code now lives under
> `src/contextly/` and has additional layers and adapters. Keep this snapshot
> for its analysis and diagrams; use the current source tree and
> `docs/BLUEPRINT.md` for current paths and behavior.

---

## 1. One-screen view

```
                         ┌──────────────────────────────────────────┐
   operator / caller     │  three front doors, one facade           │
                         │                                          │
   terminal  ────────────┼─► cli.py ──────┐                         │
   HTTP      ────────────┼─► api.py ──────┼──► rag.py               │
   python    ────────────┼─► import ──────┘    ProductionRAG        │
                         └────────────────────────┬─────────────────┘
                                                  │
              ┌───────────────────────────────────┴────────────────────────────┐
              │                                                                │
              ▼  PHASE 1 — ingestion                                            ▼  PHASE 2 — generation
   ┌──────────────────────────┐                                  ┌──────────────────────────────┐
   │ ingestion/loaders.py     │  pdf/docx/txt/md → Page[]        │ indexing/filters.py          │
   │ ingestion/chunker.py     │  Page[] → sections → Chunk[]     │   MetadataFilter → where{}   │
   │ ingestion/pipeline.py    │  orchestrate: delete→embed→write  │ indexing/store.py .search()  │
   └────────────┬─────────────┘                                  │   ANN probe + score→sim      │
                │                                                └──────────────┬───────────────┘
                │  embed_documents()                                            │ candidate_k
                ▼                                                               ▼
   ┌──────────────────────────┐                                  ┌──────────────────────────────┐
   │ indexing/embeddings.py   │◄──── same embedder, same dim ───►│ generation/reranker.py       │
   │  HashEmbedder  384       │                                  │  0.6 sem + 0.3 BM25 + 0.1 sec│
   │  GeminiEmbedder 768      │                                  │  cutoff 45% → MMR → top_k    │
   └────────────┬─────────────┘                                  └──────────────┬───────────────┘
                │                                                               │ top_k
                ▼                                                               ▼
   ┌──────────────────────────┐                                  ┌──────────────────────────────┐
   │ Chroma PersistentClient  │                                  │ generation/generator.py      │
   │  HNSW cosine             │                                  │  GeminiGenerator (API key)   │
   │  M=16 / cef=200 / sef=100│                                  │  ExtractiveGenerator (offline│
   │  collection: "docs"      │                                  └──────────────┬───────────────┘
   └──────────────────────────┘                                                 │ answer
                                                                                ▼
                                                                 ┌──────────────────────────────┐
                                                                 │ evaluation/evaluator.py      │
                                                                 │  HeuristicEvaluator (offline)│
                                                                 │  LLMJudgeEvaluator (unwired) │
                                                                 └──────────────────────────────┘
```

The two phases share exactly one thing: the embedder, and the collection that
records which embedder built it. There is no shared database, no queue, no
service boundary. Everything is one process, one directory, one Python object.

---

## 2. System context

```mermaid
flowchart LR
    subgraph actors["Actors"]
        OP["Operator<br/>(terminal)"]
        CLIENT["API client"]
        DEV["Library user<br/>(Python import)"]
    end

    subgraph sys["multiagent-ai"]
        RAG["ProductionRAG<br/>facade"]
    end

    subgraph external["External systems"]
        GEM["Google Gemini<br/>embeddings + chat"]
        FS["Local filesystem<br/>corpus + chroma_db/"]
    end

    OP -->|CLI| RAG
    CLIENT -->|HTTP| RAG
    DEV -->|import| RAG
    RAG -->|HTTPS, optional| GEM
    RAG -->|read corpus, read/write index| FS
```

Two external dependencies, one of them optional. With no API key the system is
fully offline: `HashEmbedder` replaces Gemini embeddings and
`ExtractiveGenerator` replaces the chat call. That offline property is the
single most valuable design decision in the repo, because it is what makes the
test suite and local demos possible.

---

## 3. Component graph

```mermaid
flowchart TD
    CLI["cli.py"]
    API["api.py"]
    RAG["rag.py<br/>ProductionRAG"]
    INIT["__init__.py<br/>main()"]

    subgraph ing["ingestion/"]
        L["loaders.py"]
        C["chunker.py"]
        IP["pipeline.py"]
    end

    subgraph idx["indexing/"]
        E["embeddings.py"]
        F["filters.py"]
        S["store.py"]
    end

    subgraph gen["generation/"]
        RR["reranker.py"]
        G["generator.py"]
        GP["pipeline.py"]
    end

    subgraph ev["evaluation/"]
        EV["evaluator.py"]
    end

    M["models.py<br/>(dataclasses only)"]
    T["textutil.py<br/>(stdlib only)"]
    CFG["config.py<br/>Settings"]

    INIT --> CLI
    CLI --> RAG
    API --> RAG
    RAG --> IP
    RAG --> S
    RAG --> E
    RAG --> RR
    RAG --> G
    RAG --> EV
    RAG --> F
    RAG --> CFG

    IP --> L
    IP --> C
    IP --> S
    IP --> E
    S --> E
    S --> F
    S --> CFG
    GP --> S
    GP --> RR
    GP --> G
    GP --> F
    EV --> E
    E --> CFG

    L --> M
    L --> T
    C --> M
    C --> T
    S --> M
    F --> M
    RR --> M
    RR --> T
    G --> M
    G --> T
    EV --> M
    EV --> T
    IP --> M
    GP --> M
    RAG --> M
```

### Layering, as built

| Layer | Modules | May import |
| --- | --- | --- |
| Leaves | `textutil.py`, `models.py` | stdlib only |
| Config | `config.py` | stdlib, `dotenv` |
| Domain | `ingestion/loaders.py`, `ingestion/chunker.py` | leaves |
| Adapters | `indexing/embeddings.py`, `indexing/filters.py`, `indexing/store.py` | leaves, config, 3rd-party |
| Use cases | `ingestion/pipeline.py`, `generation/pipeline.py`, `generation/reranker.py`, `generation/generator.py`, `evaluation/evaluator.py` | domain + adapters |
| Facade | `rag.py` | everything |
| Edges | `cli.py`, `api.py` | facade |

Two direction violations are worth knowing about:

1. `ingestion/pipeline.py` imports `indexing.store` and `indexing.embeddings`.
   Ingestion depends on indexing. That is a phase inversion: phase 1 reaches
   into phase 2's storage layer. It works because both take the objects as
   constructor arguments rather than importing a concrete class, but it means
   ingestion cannot be tested or reused without the indexing package.
2. `evaluation/evaluator.py` imports `indexing.embeddings.Embedder`. The
   evaluator is coupled to the retrieval embedder, which is why
   `answer_relevance` is only as good as the embedder in use.

Neither is fatal. Both make it harder to swap the vector store or run
evaluation against a different embedding space.

---

## 4. Phase 1 — ingestion sequence

```mermaid
sequenceDiagram
    autonumber
    participant Caller
    participant IP as ingestion/pipeline.py
    participant L as loaders.py
    participant C as chunker.py
    participant S as indexing/store.py
    participant E as embeddings.py
    participant DB as Chroma

    Caller->>IP: ingest_path(path, store, embedder, size, overlap)
    IP->>L: load_path(path)
    L-->>IP: list of file_path and source pairs

    loop every file
        IP->>L: load_document(file_path, source)
        L->>L: load_bytes(name, bytes)
        Note over L: pdf → 1 Page per page<br/>docx → 1 Page<br/>txt/md → 1 Page
        L-->>IP: LoadedDocument(source, doc_id, file_type, pages)

        IP->>C: chunk_document(document, size, overlap)
        C->>C: _marked_text() inserts @@PAGE:n@@
        C->>C: _sections() heading stack → section bodies
        C->>C: _split_section() size + overlap, inside section only
        C-->>IP: Chunk objects with id, prefixed text, body, metadata

        IP->>S: delete_source(source)
        S->>DB: get(where=source)
        S->>DB: delete(ids=list)

        alt chunks is empty
            IP->>IP: skip write, still report source
        else
            IP->>E: embed_documents([chunk.text])
            E-->>IP: one vector per chunk
            IP->>S: upsert(chunks, embeddings)
            S->>DB: upsert(ids, documents, metadatas, embeddings)
        end
    end

    IP-->>Caller: IngestReport(sources, chunks_written, provider)
```

### Heading detection rules

`_heading_at` (`ingestion/chunker.py:178`) tries four detectors in order:

| Detector | Pattern | Level | Guard |
| --- | --- | --- | --- |
| Markdown | `^(#{1,6})\s+(\S.*)$` | number of `#` | none |
| Numbered | `^(\d+(?:\.\d+)*)(?:[.)])?\s+(\S.{0,120})$` | dots + 1 | must look like a title **and** be followed by a blank line |
| Underline | line followed by `===` or `---` | 1 or 2 | must look like a title |
| ALL CAPS | `^[A-Z][A-Z0-9][A-Z0-9 \-:&/]{2,70}$` | always 1 | at most 8 words |

A heading pops the stack until the parent is shallower, then pushes. The path is
`" > ".join(stack titles)`. Body text accumulates until the next heading or EOF,
then flushes.

### Chunk construction

For each section, `_split_section` returns `(piece, local_start, local_end)`
spans. Each becomes:

```python
text     = f"[{section.path}]\n{body}"          # embedded and stored
body     = piece                                 # offsets refer to this
id       = f"{doc_id}:{chunk_index}:{sha256(text)[:12]}"
metadata = { ...16 fields... }
```

The `[section path]` prefix is part of the embedded text on purpose: the
embedding sees the heading context, so a chunk whose body says "within 30 days"
is retrievable as a refund answer. The structured fields are stored separately
so filters never parse the prefix.

---

## 5. Phase 2 — generation sequence

```mermaid
sequenceDiagram
    autonumber
    participant Caller
    participant GP as generation/pipeline.py
    participant F as filters.py
    participant S as indexing/store.py
    participant E as embeddings.py
    participant DB as Chroma
    participant RR as reranker.py
    participant G as generator.py

    Caller->>GP: answer_question(q, store, reranker, generator, filters, top_k, candidate_k)
    GP->>F: filters.to_where()
    F-->>GP: $and clause or None

    GP->>S: search(q, filters, candidate_k)
    S->>DB: count()
    S->>S: limit = min(candidate_k, total)
    S->>E: embed_query(q)
    S->>DB: query(embeddings=[v], n_results=limit, where=where)
    DB-->>S: ids, documents, metadatas, distances
    S->>S: score = 1 - distance  (cosine only)
    S-->>GP: RetrievedChunk list with similarity score

    GP->>RR: rerank(q, hits, top_k)
    RR->>RR: _bm25 over candidate set (k1=1.5, b=0.75)
    RR->>RR: _minmax(bm25)
    RR->>RR: 0.6*clamp(sem) + 0.3*bm25 + 0.1*token_overlap(q, section_title)
    RR->>RR: sort desc
    RR->>RR: _relative_cutoff(ratio=0.45)
    RR->>RR: _mmr(top_k, lambda=0.7) using Jaccard redundancy
    RR-->>GP: RetrievedChunk list with rerank_score

    GP->>G: generate(q, ranked)
    alt GEMINI_API_KEY set
        G->>G: GeminiGenerator → OpenAI-compatible chat
    else no key
        G->>G: ExtractiveGenerator → sentences with coverage ≥ 0.34
    end
    G-->>GP: answer string
    GP-->>Caller: GenerationResult(question, answer, chunks, filters, generator)
```

### The scoring pipeline in one line

```
recall (ANN, candidate_k=20)  →  precision (rerank, 3 signals)  →  diversity (MMR)  →  top_k=5
```

Recall is deliberately over-fetched. Precision is the reranker's job. Diversity
exists because overlapping windows from one long section otherwise fill the
context with near-copies of the same sentence.

### Evaluation sequence

```mermaid
sequenceDiagram
    autonumber
    participant Caller
    participant RAG as rag.py
    participant EV as HeuristicEvaluator
    participant E as embedder

    Caller->>RAG: evaluate_result(result, ground_truth, relevant_section)
    RAG->>RAG: build EvalSample from GenerationResult
    RAG->>EV: evaluate(sample)

    EV->>E: embed_query(claim) for each answer sentence
    loop each claim × each context
        EV->>E: embed_query(context)
        EV->>EV: supported if token_overlap ≥ 0.34 or cosine ≥ 0.45
    end
    Note over EV: faithfulness

    EV->>E: embed_query(question), embed_query(answer)
    Note over EV: answer_relevance = cosine

    loop each context
        EV->>E: embed_query(context)
        EV->>EV: relevant if cosine ≥ 0.35 or token_overlap ≥ 0.15
    end
    Note over EV: context_precision

    EV->>EV: context_recall via _coverage(ground_truth, contexts)
    EV->>EV: _hit_rate from chunk ids or section substring
    EV->>EV: composite = mean(computed metrics)
    EV-->>RAG: EvalReport
```

With `HashEmbedder` this is cheap. With `GeminiEmbedder` it is one HTTP round
trip per claim-context pair, which is the single worst performance
characteristic in the codebase. See `PRODUCTION_READINESS.md` P1-7.

---

## 6. Data model

```mermaid
classDiagram
    class Page {
        +int number
        +str text
    }
    class LoadedDocument {
        +str source
        +str doc_id
        +str file_type
        +List~Page~ pages
        +text() str
    }
    class Chunk {
        +str id
        +str text
        +str body
        +dict metadata
    }
    class RetrievedChunk {
        +str id
        +str text
        +dict metadata
        +float score
        +float rerank_score
        +citation() str
    }
    class IngestReport {
        +List~str~ sources
        +int chunks_written
        +str embedding_provider
    }
    class GenerationResult {
        +str question
        +str answer
        +List~RetrievedChunk~ chunks
        +dict filters
        +str generator
    }
    class EvalSample {
        +str question
        +str answer
        +List~str~ contexts
        +str ground_truth
        +List~str~ relevant_chunk_ids
        +List~str~ retrieved_chunk_ids
        +str relevant_section
        +List~str~ retrieved_sections
    }
    class EvalReport {
        +float faithfulness
        +float answer_relevance
        +float context_precision
        +float context_recall
        +float retrieval_hit_rate
        +float composite
        +List~str~ notes
    }

    LoadedDocument "1" --> "*" Page
    LoadedDocument --> "*" Chunk : chunk_document()
    Chunk --> RetrievedChunk : after ANN
    RetrievedChunk --> GenerationResult
    GenerationResult --> EvalSample
    EvalSample --> EvalReport
```

All records are plain dataclasses in `models.py`. No Pydantic, no ORM, no
validation. `api.py` defines its own Pydantic request models separately
(`QueryRequest`, `EvalRequest`) and maps them into these dataclasses by hand.

### Stored metadata (16 fields, per chunk)

| Field | Type | Example | Written at |
| --- | --- | --- | --- |
| `source` | str | `handbook.md` | `chunker.py:64` |
| `doc_id` | str | `9f2c...` (16 hex) | `chunker.py:65` |
| `file_type` | str | `md` | `chunker.py:66` |
| `section_title` | str | `Refund Policy` | `chunker.py:67` |
| `section_path` | str | `Company Handbook > Refund Policy` | `chunker.py:68` |
| `section_titles` | list[str] | `["company handbook", "refund policy"]` | `chunker.py:69` |
| `section_level` | int | `2` | `chunker.py:70` |
| `chunk_index` | int | `1` (document-wide) | `chunker.py:71` |
| `chunk_in_section` | int | `0` | `chunker.py:72` |
| `section_chunk_count` | int | `1` | `chunker.py:73` |
| `char_start` | int | see note | `chunker.py:74` |
| `char_end` | int | see note | `chunker.py:75` |
| `page_start` | int | `1` | `chunker.py:76` |
| `page_end` | int | `1` | `chunker.py:77` |
| `token_estimate` | int | `len(body)//4` | `chunker.py:78` |
| `content_hash` | str | sha256 of `text` | `chunker.py:79` |
| `ingested_at` | str | `2026-10-31T12:00:00Z` | `chunker.py:80` |

> **Note — `char_start` / `char_end` are not document offsets.** The blueprint
> calls them "body offsets in the document text". In practice `char_cursor`
> only advances over non-blank stripped body lines, so the values index a
> compacted body stream, not the source text. Verified: a Markdown document
> whose refund body begins at source offset 33 produced `char_start = 0`, and a
> later section produced offsets `47..63` that slice `"uest a refund wi"` while
> its body is `"Approval needed."`. Do not use these fields for highlighting
> until P0-2 is fixed.

### Collection-level metadata

`VectorStore._index_metadata()` writes both the Chroma-native `hnsw:*` keys and
duplicate `ann_*` keys, because Chroma may consume and hide the `hnsw:*` ones on
read-back:

```python
{"hnsw:space": "cosine", "hnsw:M": 16,
 "hnsw:construction_ef": 200, "hnsw:search_ef": 100,
 "ann_space": "cosine", "ann_m": 16,
 "ann_construction_ef": 200, "ann_search_ef": 100,
 "embedding_provider": "local-hash", "embedding_dim": 384}
```

The `embedding_provider` / `embedding_dim` pair is the guard that prevents
mixing vector spaces. `_open_collection` raises `IndexMismatch` when either
differs from the current embedder (`store.py:60-71`).

---

## 7. Collection lifecycle

```mermaid
stateDiagram-v2
    [*] --> Absent
    Absent --> Created: VectorStore.__init__<br/>create_collection(metadata)
    Created --> Open: reopen with matching provider+dim
    Created --> Mismatch: reopen with different provider or dim
    Mismatch --> [*]: raise IndexMismatch
    Open --> Ingested: upsert()
    Ingested --> Ingested: re-ingest same source<br/>(delete_source then upsert)
    Ingested --> Open: query()
    Open --> Deleted: reset() → rmtree(chroma_path)
    Ingested --> Deleted: reset() → rmtree(chroma_path)
    Deleted --> Absent: next VectorStore() creates fresh
```

Important consequence: `reset()` deletes the directory out from under the live
`ProductionRAG` instance, leaving `store.client` and `store.collection` set to
`None` (`store.py:98-105`). Any later call on that instance raises
`AttributeError: 'NoneType' object has no attribute 'count'`. The CLI survives
this because `reset` is a terminal command. A long-lived API process would not.
See P0-4.

---

## 8. Configuration surface

`Settings` is a frozen dataclass (`config.py:21`) built by `Settings.from_env()`.
`load_dotenv()` runs at **import time** (`config.py:11`), so the environment is
snapshotted before any caller can intervene.

| Field | Env var | Default | Read from env? |
| --- | --- | --- | --- |
| `gemini_api_key` | `GEMINI_API_KEY` or `key` | `None` | yes |
| `embedding_provider` | `EMBEDDING_PROVIDER` | `auto` | yes |
| `embedding_model` | `EMBEDDING_MODEL` | `models/gemini-embedding-001` | yes |
| `embedding_dim_gemini` | — | `768` | **no** |
| `chat_model` | `CHAT_MODEL` | `gemini-2.5-flash` | yes |
| `gemini_base_url` | — | Google OpenAI-compat URL | **no** |
| `chroma_path` | `CHROMA_PATH` | `./chroma_db` | yes |
| `collection_name` | `COLLECTION_NAME` | `docs` | yes |
| `chunk_size` | `CHUNK_SIZE` | `800` | yes |
| `chunk_overlap` | `CHUNK_OVERLAP` | `120` | yes |
| `top_k` | `TOP_K` | `5` | yes |
| `candidate_k` | `CANDIDATE_K` | `20` | yes |
| `hnsw_space` | — | `cosine` | **no** |
| `hnsw_m` | `HNSW_M` | `16` | yes |
| `hnsw_construction_ef` | `HNSW_CONSTRUCTION_EF` | `200` | yes |
| `hnsw_search_ef` | `HNSW_SEARCH_EF` | `100` | yes |
| `rerank_semantic_weight` | — | `0.60` | **no** |
| `rerank_bm25_weight` | — | `0.30` | **no** |
| `rerank_section_weight` | — | `0.10` | **no** |
| `mmr_lambda` | — | `0.7` | **no** |

The five bolded rows are tunable only by constructing `Settings` in Python.
Tests do exactly that, which is why they can pin `local-hash` regardless of the
developer's `.env`.

`resolved_embedding_provider()` collapses `auto` to `gemini` when a key exists
and `local-hash` otherwise. That one function decides whether the process makes
network calls.

---

## 9. Entry points

### Python

```python
from multiagent_ai import ProductionRAG, Settings
rag = ProductionRAG()                       # reads env
rag.ingest(Path("examples/corpus"))         # → IngestReport
rag.query("refund window")                  # → GenerationResult
rag.evaluate_result(result, ground_truth=...)  # → EvalReport
rag.reset()                                 # → Path (destroys the instance)
```

### CLI (`cli.py`, console script `multiagent-ai`)

| Command | Wires | Output |
| --- | --- | --- |
| `ingest PATH` | `rag.ingest` | JSON `{sources, chunks_written, embedding_provider}` |
| `query Q [--filter] [--source] [--section] [--file-type] [--top-k]` | `parse_filter_expression` → `rag.query` | JSON `{answer, generator, filters, chunks[]}` |
| `eval DATASET.json` | per row: `rag.query` + `rag.evaluate_result` | JSON array of per-question scores |
| `stats` | `store.count`, `store.index_metadata` | JSON `{count, embedding_provider, index}` |
| `reset` | `rag.reset` | JSON `{removed, exists}` |
| `serve [--host] [--port]` | `create_app(rag=rag)` → `uvicorn.run` | HTTP server |

`serve` reuses the already-constructed `rag`, so there is exactly one Chroma
client per process. That was fixed deliberately; opening a second client is what
made `reset` fail on Windows-style file locks.

### HTTP (`api.py`)

| Method | Path | Body | Notes |
| --- | --- | --- | --- |
| GET | `/health` | — | `{status, chunks, embedding_provider}` |
| POST | `/ingest` | multipart `file` | writes to a temp dir, then `rag.ingest` |
| POST | `/query` | `QueryRequest` | filter fields map 1:1 to `MetadataFilter` |
| POST | `/evaluate` | `EvalRequest` | runs query then heuristic eval |
| DELETE | `/documents/{source}` | — | `store.delete_source` |

No authentication, no rate limiting, no request-size cap, no CORS policy, no
timeouts. Treat the API as a local development surface until P0-7 is closed.

---

## 10. Invariants and where they are enforced

`AGENTS.md` lists invariants. This is the honest mapping from invariant to code.

| Invariant (from `AGENTS.md`) | Enforced where | Status |
| --- | --- | --- |
| Chunks do not cross section boundaries | `chunker.py:55-85` — one loop iteration per `_Section` | **Holds**; tested by `test_sections_do_not_bleed` |
| Every chunk carries the documented metadata | `chunker.py:63-81` | Holds for Markdown/TXT; DOCX loses `section_*` (P0-1) |
| Metadata values are scalars except `section_titles` | `chunker.py:69` is the only list | Holds |
| Filters run in the `where` clause before ANN | `filters.py:23-46`, `store.py:117-123` | Holds |
| Collection is HNSW cosine with `ann_*` copies | `store.py:29-44` | Holds |
| `VectorStore` raises `IndexMismatch` on provider/dim drift | `store.py:60-71` | Holds; tested |
| Re-ingest deletes the source's chunks first | `ingestion/pipeline.py:31` | Holds, but non-atomically (P0-3) |
| Hybrid reranker is always in the query path | `generation/pipeline.py:23` | Holds; it is not optional |
| Answers cite chunks or say "not in the index" | Prompt only (`generator.py:13-21`) | **Not enforced** in output (P0-6) |
| Extractive generator is the offline path | `generator.py:83-86` | Holds |
| Heuristic evaluator works with no API key | `evaluator.py` uses only the injected embedder | Holds |

The gap between "prompt asks for citations" and "output contains valid
citations" is the most important thing on that table. Everything else is
structural and therefore hard to break accidentally. Citation compliance is a
model behavior, so it needs a post-check.

---

## 11. Error handling as built

```mermaid
flowchart TD
    A["ingest / query call"] --> B{which layer}
    B -->|loaders| C["UnsupportedFileType<br/>ValueError on corrupt PDF/DOCX/encoding"]
    B -->|chunker| D["ValueError on chunk_size ≤ 0<br/>or overlap ≥ size"]
    B -->|store| E["IndexMismatch on provider/dim drift<br/>ValueError on len(chunks) ≠ len(embeddings)"]
    B -->|generator| F["ValueError if gemini chosen without key"]
    B -->|evaluator| G["ValueError if judge returns no JSON"]
    B -->|api| H["HTTPException 400 for loader/ValueError"]
    C --> I["propagates: no per-file isolation<br/>one bad file aborts the whole ingest"]
    E --> I
```

Notable: `ingest_path` has no per-file `try/except`. One unreadable PDF in a
directory of 500 aborts the run after some files have already been written. The
`IngestReport` is never returned, so the operator cannot tell what succeeded.
That is a partial-write failure mode with no receipt.

---

## 12. Extension points that already exist

These are the seams where new behavior is cheap to add, because the design
already anticipates it:

| Seam | How to extend | Cost |
| --- | --- | --- |
| New file type | add a branch in `loaders.load_bytes` + `SUPPORTED` | small |
| New heading syntax | add a detector in `_heading_at` | small |
| New chunk field | add to the dict in `chunker.py:63` + blueprint table | small |
| New filter | add a field to `MetadataFilter` + `to_where` + `as_dict` | small |
| New embedder | implement `Embedder` protocol, add to `build_embedder` | medium (needs re-ingest) |
| New vector store | reimplement `VectorStore`'s 5 methods | medium |
| New generator | implement `.name` and `.generate()` | small |
| New reranker | implement `.rerank()` | small |
| New metric | add to `EvalReport` + `HeuristicEvaluator.evaluate` | small |
| New API route | add inside `create_app` | small |

The `Embedder` protocol is the only place a `Protocol` is used, and it is the
right one: it is the boundary that decides whether the process touches the
network.

---

## 13. What is structurally absent

Drawn as the same diagram with the missing pieces marked. This is the shortest
answer to "what do I build next" — details and ordering in `ROADMAP.md`.

```
   files ──► loaders ──► chunker ──► embedder ──► Chroma ──► rerank ──► generate ──► evaluate
     │           │           │           │           │          │          │           │
     │           │           │           │           │          │          │           └─ ✗ no judge wiring
     │           │           │           │           │          │          └─ ✗ no citation validation
     │           │           │           │           │          │             ✗ no prompt-injection guard
     │           │           │           │           │          └─ ✗ no cross-encoder (deliberate)
     │           │           │           │           └─ ✗ no batching, no backup, no manifest
     │           │           │           │              ✗ single writer, no server mode
     │           │           │           └─ ✗ no cache, no retry, no timeout
     │           │           └─ ✗ no docx structure, no token boundaries, wrong char offsets
     │           └─ ✗ no OCR, no tables, no non-UTF8
     └─ ✗ no per-file isolation, no checksum short-circuit

   cross-cutting: ✗ logging  ✗ metrics  ✗ tracing  ✗ auth  ✗ CI  ✗ lint/types  ✗ packaging
```
