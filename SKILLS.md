# Skills

These are the workflows for an agent working on this RAG system. Follow one
skill end to end, and record any design change in `docs/BLUEPRINT.md`.

## rag-ingest

Use this when adding a file type, changing chunk boundaries, or changing the
metadata written to the index.

1. Read the metadata table and the section-chunking rules in `docs/BLUEPRINT.md`.
2. Load pages in `src/contextly/ingestion/loaders.py`. Do not chunk there.
3. `section` in `ingestion/chunker.py` must not cross sections. The CLI
   default, when `CHUNKER` is unset, is `fixed`. Other strategies are classes
   in `ingestion/strategies.py`,
   registered with `register_chunker`. They may cross headings and still fill
   every metadata field.
4. Put every field from the blueprint on `Chunk.metadata` in `domain.py`. Scalars only, except `section_titles`.
5. Embed `Chunk.text` (the text with the `[section path]` prefix) and upsert
   through the `VectorIndex` from `open_store`. Delete the previous rows for that `source` first.
6. Add a fixture under `tests/` that proves the new boundary or field.
7. Run `uv run pytest`.

## rag-generate

Use this when changing retrieval, filters, reranking, or the answer prompt.

1. Keep the order: optional query rewrite, metadata filter, ANN semantic
   search, hybrid rerank, diversity pass, parent expansion, grounded generation.
   Rewrite variants are extra probes. Rerank still uses the original question.
   The default rewriter is `off`.
2. Add filter fields in `MetadataFilter.to_where` and `MetadataFilter.to_sql`
   so they run inside the store, not as a Python loop after a full scan.
3. Ask the index for `candidate_k` neighbors, then rerank down to `top_k`.
4. If the answer can add a fact that is not in a retrieved chunk, stop and
   tighten the prompt or the extractive fallback. When the chunks do not
   contain the answer, the reply is "No. The indexed documents do not contain
   information about that." Attach a citation, including the passage, for
   every chunk the answer uses. A refusal cites nothing.
5. Cover the change with a query test in `tests/app/test_service.py` or a rerank
   test in `tests/generation/test_reranker.py`. Filter changes belong in
   `tests/indexing/test_filters.py`.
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
