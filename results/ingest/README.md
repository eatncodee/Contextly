# Upload benchmark, 2026-12-25

One laptop (Intel i5-10310U, 4 cores, 8 threads) ran everything: the API, the
workers, Postgres 17 with pgvector, Redis 8, and the load. Profile
`production` (BGE small embeddings and a cross-encoder, both on the CPU).
Each run uploads 12 new documents, two corpus pages each, from 4 uploaders.
"Before" is `main` at `c1cc38f`.

## Ingestion alone

| Run | Upload reply, p95 | Documents per minute | Repeat |
| --- | --- | --- | --- |
| Before | 35,604 ms | 12.3 | 12.0 |
| Local queue | 22 ms | 9.6 | |
| Redis, 1 worker | 33 ms | 8.5 | 8.7 |
| Redis, 2 workers | 37 ms | 9.6 | |
| Redis, 4 workers | 39 ms | 10.4 | 10.4 |

## With one client querying all the time

| Run | Query, p50 | Query, p95 | Documents per minute |
| --- | --- | --- | --- |
| Before | 4,122 ms | 5,887 ms | 9.5 |
| Before, repeated | 4,146 ms | 5,826 ms | 8.6 |
| Local queue | 2,609 ms | 3,701 ms | 6.3 |
| Redis, 2 workers | 2,287 ms | 2,807 ms | 5.2 |
| Redis, 4 workers | 2,279 ms | 3,009 ms | 5.3 |
| Redis, 4 workers, before tuning | 5,095 ms | 9,701 ms | 7.7 |

A query with nothing else running took 566 to 1,100 ms.

## What this shows

- Uploads answer in under 70 ms in every run, because the reply no longer waits for
  embedding. The document becomes searchable after about as long as before.
- Throughput on one machine is lower than before, not higher. Embedding is the
  bottleneck and already used every core. Workers on other machines should
  raise it, but that needs shared upload storage and was not measured.
- Workers first made queries slower. They now run at low priority with two
  embedding threads each, so queries finish sooner and uploads take longer.

## Limits

12 documents per run and one or two repeats on a laptop that was thermally
limited: read differences under about 10% as noise. Query percentiles come
from 20 to 60 queries.

## Reproduce

`runs/*.json` holds the output of each run.

```bash
python scripts/bench_ingest.py --label mine --documents 12 --pages 2 --uploaders 4
python scripts/bench_ingest.py --label mine --documents 12 --pages 2 --uploaders 4 --no-queries
python scripts/crash_test.py --documents 100
```
