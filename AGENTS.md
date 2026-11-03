# Agent instructions

Mandatory: before any work in this repo, read this file and follow every instruction in it, including anything added under Additions. Then read `docs/BLUEPRINT.md` and follow it. Update `docs/BLUEPRINT.md` in the same change when behavior changes.

This repository is Contextly, a production RAG system with two phases: ingestion and
generation.

`SKILLS.md` describes the three workflows an agent should follow: ingest,
generate, and evaluate. Use those steps instead of inventing a second chunking
or scoring path.

## Invariants

- `section` does not cross section boundaries. A heading path is stored on
  every chunk as `section_path` and `section_title`. The process default is
  `fixed`: `Settings.from_env` uses `fixed` when `CHUNKER` is unset, so the
  first ingest and the metric run use fixed windows. A `Settings` object
  built in code still defaults to `section`. Other chunkers are selected with
  `CHUNKER` or `ingest --chunker` and may span headings. They still store
  those fields: `section_path` is the heading that covers the most characters,
  and `section_titles` lists every heading touched.
- Every chunk carries the metadata fields listed in `docs/BLUEPRINT.md`.
  Values are scalars, except `section_titles`, a list of lowercase headings.
- Metadata filters are applied in the vector store `where` clause before the
  ANN probe.
- The collection is an HNSW index (`hnsw:space=cosine`, plus `ann_*` copies of
  the parameters). `DATABASE_URL` selects pgvector. Until that URL is set,
  the store is the local Chroma index, so ingest and eval still run. Do not
  mix embedding providers or dimensions in one collection. The store raises
  `IndexMismatch` when they differ.
- Re-ingesting a source deletes that source's chunks first.
- The default reranker is the hybrid of semantic similarity, BM25, and section
  title overlap, followed by a diversity pass. Do not skip it in the query path.
- Answers cite retrieved chunks or say the information is not in the index.
  Every RAG call attaches a citation for each chunk that was retrieved and
  used. A citation names the source, section path, and chunk index, and
  includes the passage so the reader can check it. If the indexed documents
  do not contain the answer, say so. Do not guess, fill gaps, or use outside
  knowledge. Say no when the information is not there.
  The extractive generator is the offline path. Gemini is used when
  `GEMINI_API_KEY` (or the voice assistant's `key`) is set.
- The heuristic evaluator must keep working with no API key.

## Layout

Dependencies point downward. Do not import a layer from a layer below it.

- `domain.py` records only. No files, network, or index.
- `text.py` token and sentence helpers. No I/O.
- `config.py` environment and index settings.
- `indexing/` embeddings, metadata filters, the `VectorIndex` port, Chroma, pgvector.
- `ingestion/` phase 1 loading and chunking. `ingest_path` is the write path.
- `generation/` phase 2 rewrite, rerank, grounded generation, query pipeline.
- `evaluation/` heuristic evaluator and optional LLM judge.
- `compare.py` at the package root is the application-level chunker harness;
  it composes `ProductionRAG` and writes the evaluation ledger.
- `app.py` `ProductionRAG`, the only object the CLI and API construct.
- `interfaces/` CLI, HTTP, and the chat page.
- `tests/` mirrors those packages and root-level workflows. Do not put a loader
  assertion in an HTTP test.

## Commands

```bash
uv run contextly ingest examples/corpus
uv run contextly query "How long do customers have to request a refund?"
uv run contextly query "remote days" --section "Remote Work"
uv run contextly eval examples/eval_set.json
CHUNKER=fixed uv run contextly compare examples/chunker_bench examples/chunker_bench/eval.json
uv run contextly stats
uv run contextly reset
uv run pytest
```

Set `EMBEDDING_PROVIDER=local-hash` when a Gemini key is present but the run
must stay offline. Tests build `Settings` directly and always use the local
embedder.

## What not to port from the voice assistant

The voice project (`Real-Time-Full-Duplex-Voice-RAG-Assistant`) contributed the
original Chroma client, Gemini embedding call, file loaders, and grounded
prompt. Leave STT, TTS, VAD, and the WebSocket duplex loop in that project.
Do not restore fixed-size chunking or a search function that drops metadata.

## Additions

- Every RAG answer carries `citations` for the chunks that were retrieved and
  used to write it. Each citation includes the source, section, chunk index,
  and the passage text. The chat page lists those sources behind a control
  the reader can open. A refusal has an empty citation list.
- If the documents do not contain the answer, the generator must say no. The
  required sentence is: "No. The indexed documents do not contain information
  about that." Do not invent a fact, infer one, or answer from outside
  knowledge. The Gemini system prompt uses that same rule.
- The Gemini system prompt asks for a helpful, crisp answer that leads with
  the result. It explains only when the question asks for depth, such as
  why, how, or an explicit request to explain.

