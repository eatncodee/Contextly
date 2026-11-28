# Contextly

Two-phase retrieval for documents:

1. **Ingestion** loads PDF, DOCX, TXT, and Markdown, splits them with the
   active chunker (`fixed` unless `CHUNKER` says otherwise), stores a full
   metadata record on every chunk, and writes an HNSW approximate
   nearest-neighbor index.
2. **Generation** filters that index by metadata, runs semantic search,
   reranks the candidates, and answers from the retrieved chunks. An evaluator
   scores faithfulness, relevance, context precision, context recall, and
   retrieval hit rate.

The document path started from the voice assistant
(`Real-Time-Full-Duplex-Voice-RAG-Assistant`): Chroma, Gemini embeddings, and
file loading. Section-aware chunking, metadata filters, the ANN configuration,
the reranker, and the evaluator are new. Design notes and the running log live
in `docs/BLUEPRINT.md`. Later decisions go in `docs/DESIGN_LOG.md`.
The roadmap lives in `docs/VISION.md`; agent rules live in `AGENTS.md`.

The code is split by job: `domain` holds records, `ingestion` turns files
into chunks, `indexing` stores vectors, `generation` writes the answer,
`evaluation` scores it, and `app.py` is the object the CLI and HTTP API call.

## Setup

```bash
uv sync --group dev
cp .env.example .env
```

`EMBEDDING_PROVIDER=auto` uses Gemini when `GEMINI_API_KEY` is set (the voice
assistant's `key` variable still works) and a local hashing embedder
otherwise. The local embedder is what the tests use. It is deterministic and
weaker than Gemini. The collection records which embedder built it.

## Use

```bash
uv run contextly ingest examples/corpus
uv run contextly query "How long do customers have to request a refund?"
uv run contextly query "remote days" --section "Remote Work"
uv run contextly query "refund and remote days" --rewrite heuristic
uv run contextly eval examples/eval_set.json
CHUNKER=fixed uv run contextly compare examples/chunker_bench examples/chunker_bench/eval.json
uv run contextly stats
uv run contextly serve
```

Open `http://127.0.0.1:8000` for the chat page. **Add docs** on the empty
chat, or the upload button beside the message box, sends PDF, DOCX, TXT, or
Markdown to `POST /ingest`. Questions go to `POST /query`. Past chats stay in
the browser. The sidebar library lists what is in the index.

`CHUNKER` in `.env` selects the one active chunker. It starts as `fixed`.
`compare` scores that
chunker and updates `chunker_results.json` beside the dataset. Change
`CHUNKER` and run the same command to score the next one.

`POST /ingest` accepts a file. `POST /query` accepts `question` plus optional
`source`, `file_type`, `section`, `section_level_max`, `page_min`, and
`page_max`. `GET /documents` lists indexed sources. `POST /evaluate` runs the
same query and returns the rubric.

Query logging is off by default. Set `QUERY_LOG_PATH` to append each query,
returned chunks, and generated answer to a JSONL file.
Install the optional Ragas evaluator and compare chunking strategies with
Ragas metrics using:

```bash
uv sync --extra ragas
uv run contextly compare examples/corpus examples/eval_set.json --evaluator ragas
```

Ragas requires `ground_truth` for every evaluation sample to calculate context
precision and recall. Its LLM configuration follows the Ragas provider
configuration; the default heuristic evaluator remains offline. To export
query observations to Langfuse, install `uv sync --extra observability` and set
`LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` (plus `LANGFUSE_HOST` for a
self-hosted instance).

## Index

HNSW, cosine space, `M=16`, construction ef `200`, search ef `100`. Set
`DATABASE_URL` (see `.env.example`) and the next ingest writes pgvector.
Until that URL is set, the index is local Chroma, so ingest and eval still
run. Filters are pushed into the query. The reranker mixes semantic
similarity, BM25, and section-title overlap, then drops near-duplicate
overlap chunks.

## Checks

```bash
uv run ruff check src tests
uv run mypy
uv run pytest
```

CI runs all three on every pull request.
