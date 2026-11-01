# Production RAG

Two-phase retrieval for documents:

1. **Ingestion** loads PDF, DOCX, TXT, and Markdown, splits them on section
   boundaries, stores a full metadata record on every chunk, and writes an
   HNSW approximate nearest-neighbor index.
2. **Generation** filters that index by metadata, runs semantic search,
   reranks the candidates, and answers from the retrieved chunks. An evaluator
   scores faithfulness, relevance, context precision, context recall, and
   retrieval hit rate.

The document path started from the voice assistant
(`Real-Time-Full-Duplex-Voice-RAG-Assistant`): Chroma, Gemini embeddings, and
file loading. Section-aware chunking, metadata filters, the ANN configuration,
the reranker, and the evaluator are new. Design notes and the running log live
in `docs/BLUEPRINT.md`. Agent workflows live in `AGENTS.md` and `SKILLS.md`.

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
uv run multiagent-ai ingest examples/corpus
uv run multiagent-ai ingest examples/corpus --chunker recursive
uv run multiagent-ai query "How long do customers have to request a refund?"
uv run multiagent-ai query "remote days" --section "Remote Work"
uv run multiagent-ai query "refund and remote days" --rewrite heuristic
uv run multiagent-ai eval examples/eval_set.json
uv run multiagent-ai compare examples/corpus examples/eval_set.json
uv run multiagent-ai stats
uv run multiagent-ai serve
```

`POST /ingest` accepts a file. `POST /query` accepts `question` plus optional
`source`, `file_type`, `section`, `section_level_max`, `page_min`, and
`page_max`. `POST /evaluate` runs the same query and returns the rubric.

Every query is appended to `./logs/queries.jsonl` (override with
`QUERY_LOG_PATH`) with its question, all returned chunks, and generated answer.
Install the optional Ragas evaluator and compare chunking strategies with
Ragas metrics using:

```bash
uv sync --extra ragas
uv run multiagent-ai compare examples/corpus examples/eval_set.json --evaluator ragas
```

Ragas requires `ground_truth` for every evaluation sample to calculate context
precision and recall. Its LLM configuration follows the Ragas provider
configuration; the default heuristic evaluator remains offline. To export
query observations to Langfuse, install `uv sync --extra observability` and set
`LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` (plus `LANGFUSE_HOST` for a
self-hosted instance).

## Index

Chroma HNSW, cosine space, `M=16`, construction ef `200`, search ef `100`.
Filters are pushed into the query. The reranker mixes semantic similarity,
BM25, and section-title overlap, then drops near-duplicate overlap chunks.

## Tests

```bash
uv run pytest
```
