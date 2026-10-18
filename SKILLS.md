# Skills

These are the workflows for an agent working on this RAG system. Follow one
skill end to end, and record any design change in `docs/BLUEPRINT.md`.

## rag-ingest

Use this when adding a file type, changing chunk boundaries, or changing the
metadata written to the index.

1. Read the metadata table and the section-chunking rules in `docs/BLUEPRINT.md`.
2. Load pages in `src/multiagent_ai/ingestion/loaders.py`. Do not chunk there.
3. Detect headings and split inside `src/multiagent_ai/ingestion/chunker.py`.
   A chunk must not contain text from two sections.
4. Put every field from the blueprint on `Chunk.metadata`. Scalars only, except `section_titles`.
5. Embed `Chunk.text` (the text with the `[section path]` prefix) and upsert
   through `VectorStore`. Delete the previous rows for that `source` first.
6. Add a fixture under `tests/` that proves the new boundary or field.
7. Run `uv run pytest`.

## rag-generate

Use this when changing retrieval, filters, reranking, or the answer prompt.

1. Keep the order: metadata filter, ANN semantic search, hybrid rerank,
   diversity pass, grounded generation.
2. Add filter fields in `MetadataFilter.to_where` so they run inside Chroma,
   not as a Python loop after a full scan.
3. Ask the index for `candidate_k` neighbors, then rerank down to `top_k`.
4. If the answer can add a fact that is not in a retrieved chunk, stop and
   tighten the prompt or the extractive fallback.
5. Cover the change with a query test in `tests/test_pipeline.py` or a rerank
   test in `tests/test_filters_and_rerank.py`.
6. Run `uv run pytest`.

## rag-evaluate

Use this when changing scores or adding a metric.

1. The default scorer is `HeuristicEvaluator`. It must run with `HashEmbedder`
   and no network.
2. Report faithfulness, answer relevance, context precision, context recall
   (when ground truth exists), and retrieval hit rate (when an expected
   section or chunk id exists).
3. The composite score averages only the metrics that were computed.
4. `LLMJudgeEvaluator` is optional. If the model does not return JSON, raise.
   Do not invent a passing score.
5. Add a case where a supported answer scores higher than an unsupported one.
6. Run `uv run pytest`.
