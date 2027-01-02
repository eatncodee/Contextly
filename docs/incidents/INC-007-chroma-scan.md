# INC-007 | Paged reads for large Chroma collections

The December 29 scale test indexed 100,000 synthetic documents and completed
dense searches. The first hybrid search stopped during BM25 warm-up. Chroma
1.5.9 reported SQLite error 1, `too many SQL variables`, from a single
`collection.get` call for the entire pool. Severity was S2 in the test environment.

## Fix

> Replaced by the batched reads in [INC-009](INC-009-chroma-size-limits.md),
> which let smaller reads run during a write.

Read metadata in pages of 2,048 records. Reuse the same predicate on every
page and hold the adapter's write lock while reading so that offsets stay
stable. Source listing and the metadata lookup for deletion share the reader.
BM25 still scores the entire eligible pool.

## Verification

The filtered scan test in [test_chroma.py](../../tests/indexing/test_chroma.py)
uses two-record batches, interleaved tenants, a final partial batch and an exact
batch boundary. The [scale benchmark](../../scripts/bench_latency.py) checks the
number of distinct IDs after each build and requires 40 distinct candidates
per search. It saves each completed index size before attempting the next.
