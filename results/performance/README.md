# Retrieval scale and query latency

Across 200 Kubernetes queries, the offline production pipeline retrieved
40 candidates in a median **55 ms**. Including cross-encoder reranking and
an extractive answer or refusal, median latency was **1.68 s** and p95 was
**2.25 s**.

A separate test indexed **100,000 synthetic, single-chunk documents** with
local hashing on a four-core CPU. With one client, dense retrieval took
**12.94 ms** at the median and **15.29 ms** at p95. With four clients,
throughput reached **90.6 dense searches/s** or **2.7 hybrid searches/s**.
These figures cover candidate retrieval only.

## Offline production queries

One client ran [the production profile](../../profiles/production.toml) on
147 Kubernetes pages, indexed as 4,872 child chunks. BGE-small embeds each
query. The hybrid retriever combines dense search and BM25, then a cross-encoder
ranks 40 candidates and retains five.

| Stage | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: |
| Hybrid retrieval | 55.055 | 94.38 | 131.64 |
| Cross-encoder and parent expansion | 1,617.93 | 2,197.16 | 2,700.32 |
| Abstention and extractive generation | 0.97 | 1.73 | 2.75 |
| Full query | 1,684.50 | 2,250.46 | 2,759.30 |

Throughput was 0.578 queries/s over 345.84 seconds. The process
peaked at 1,538.6 MiB of resident memory. Stage timings come from the
pipeline clock. The outer clock measures the full `ProductionRAG.query` call
and result checks. Each percentile is calculated independently. The stage
percentiles cannot be added to obtain the full-query percentile.

The document embedding cache shortened setup. Query embeddings were computed
on every call. [Full samples](kubernetes.json) include both answers and refusals.

## Retrieval at three index sizes

The scale test builds a separate Chroma index. Each synthetic document has a
unique record number, a source name and one 40-word window from the concatenated
Kubernetes pages. Starting positions are sampled without replacement with seed
42. Windows overlap and can cross page boundaries. This measures retrieval cost
as the index grows. The synthetic documents have no relevance labels.

| Documents | Indexing time (s) | Documents/s | Peak RSS (MiB) |
| ---: | ---: | ---: | ---: |
| 1,000 | 0.74 | 1,355.4 | 188.8 |
| 10,000 | 11.30 | 885.1 | 278.7 |
| 100,000 | 153.01 | 653.5 | 921.0 |

The build timer includes constructing records, computing 384-dimensional
local hash embeddings and writing batches of 500 through the store's
`upsert` method. Times are cumulative as one index grows. File loading,
offset selection, ID checks, searches and BM25 cache construction are outside the
timer. [Upload throughput](../ingest/README.md) measures the separate API
and queue path. Peak RSS is the Linux high-water mark for the entire process
through each checkpoint, including warm-up and both retrieval modes.

| Documents | Search | Clients | p50 (ms) | p95 (ms) | p99 (ms) | Queries/s |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 1,000 | Dense | 1 | 3.59 | 4.74 | 5.18 | 269.75 |
| 1,000 | Dense | 4 | 7.97 | 10.78 | 11.43 | 462.28 |
| 1,000 | Hybrid | 1 | 8.34 | 11.06 | 11.79 | 117.20 |
| 1,000 | Hybrid | 4 | 24.42 | 30.68 | 35.60 | 161.85 |
| 10,000 | Dense | 1 | 4.94 | 6.16 | 7.27 | 195.62 |
| 10,000 | Dense | 4 | 10.73 | 13.80 | 16.69 | 360.96 |
| 10,000 | Hybrid | 1 | 37.85 | 59.24 | 74.34 | 25.49 |
| 10,000 | Hybrid | 4 | 147.06 | 253.13 | 320.95 | 25.45 |
| 100,000 | Dense | 1 | 12.94 | 15.29 | 18.74 | 76.84 |
| 100,000 | Dense | 4 | 43.02 | 65.10 | 71.55 | 90.58 |
| 100,000 | Hybrid | 1 | 365.14 | 566.00 | 684.51 | 2.61 |
| 100,000 | Hybrid | 4 | 1,420.56 | 2,475.91 | 2,948.74 | 2.69 |

Both modes include query embedding, unfiltered search and validation of 40
distinct candidates. Dense search uses Chroma HNSW. Hybrid adds cached BM25
and reciprocal rank fusion. Neither mode reranks or generates an answer.
[Full samples](scale.json) retain all 2,400 measured searches.

## Quality check

The Kubernetes query timings above were measured before the
[paged Chroma read](../../docs/incidents/INC-007-chroma-scan.md). The
timed queries used the warmed BM25 cache. The scale tables come from the
completed rerun after the change. They include only configurations that
passed the full index count and distinct ID checks.

After the change, we ran `04-bm25` and `06-bge-hybrid` on all 200 Kubernetes
questions each. All quality metrics matched their previous values, with zero
errors across 400 evaluations. The [verification table](RESULTS.md) and
[ledger](ledger.json) are separate from the [original ledger](../ledger.json).

## Method and reproduction

- Intel Core i5-10310U, four cores, eight logical CPUs, 16 GB RAM, Linux,
  Python 3.14.3, Chroma 1.5.9. One local process per command.
- Each row uses the same 200 [Kubernetes questions](../../evals/k8s/golden.jsonl)
  in file order after five warm-up calls. Workers take the next question as
  soon as they finish. Each latency starts inside a worker. Throughput divides
  200 completions by wall time for the whole measured batch.
- Percentiles use nearest rank on the 200 samples in each row. The p99 is the
  third-slowest call. Each row reports one run on a shared laptop. Treat
  the tail as descriptive of this run. The timers exclude HTTP and model loading.
- The script creates a temporary index for each command. An exception or an
  incomplete candidate list aborts the run. No hosted requests are required.

Run from the repository root. The production run needs the local models,
which may download on first use. Supply `--document-cache .contextly/embeddings.db`
to the Kubernetes timing command to reuse document embeddings if available.

```bash
uv sync --locked --extra local
export PYTHON_DOTENV_DISABLED=1 ANONYMIZED_TELEMETRY=False
export RAYON_NUM_THREADS=2 TOKENIZERS_PARALLELISM=false
uv run --no-sync python scripts/bench_latency.py --out /tmp/kubernetes.json
uv run --no-sync python scripts/bench_latency.py --scale 1000 10000 100000 --out /tmp/scale.json
VECTOR_STORE=chroma uv run --no-sync contextly bench profiles/ladder/04-bm25.toml profiles/ladder/06-bge-hybrid.toml --ledger /tmp/contextly-check/ledger.json
```
