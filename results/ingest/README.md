# Upload benchmark, 2026-12-25

One laptop (Intel i5-10310U, 4 cores, 8 threads) ran everything: the API, the
workers, Postgres 17 with pgvector, Redis 8, and the load. Profile
`production` (BGE small embeddings and a cross-encoder, both on the CPU).
Each run uploads 12 new documents, two corpus pages each, from 4 uploaders.
"Before" is `main` at `c1cc38f`.

## Ingestion alone

| Run | Slowest upload reply | Median time until searchable | Documents per minute | Repeat |
| --- | --- | --- | --- | --- |
| Before | 35,604 ms | 21.3 s | 12.3 | 12.0 |
| Local queue | 22 ms | 26.6 s | 9.6 | |
| Redis, 1 worker | 33 ms | 31.3 s | 8.5 | 8.7 |
| Redis, 2 workers | 37 ms | 27.0 s | 9.6 | |
| Redis, 4 workers | 39 ms | 25.2 s | 10.4 | 10.4 |

## With one client querying all the time

| Run | Query p50 | Query p95 | Slowest query | Median time until searchable | Documents per minute |
| --- | --- | --- | --- | --- | --- |
| Before | 4,122 ms | 5,887 ms | 5,887 ms | 20.0 s | 9.5 |
| Before, repeated | 4,146 ms | 5,826 ms | 5,826 ms | 22.8 s | 8.6 |
| Local queue | 2,609 ms | 3,701 ms | 3,830 ms | 31.3 s | 6.3 |
| Redis, 2 workers | 2,287 ms | 2,807 ms | 2,997 ms | 39.3 s | 5.2 |
| Redis, 4 workers | 2,279 ms | 3,009 ms | 3,356 ms | 41.0 s | 5.3 |
| Redis, 4 workers, before tuning | 5,095 ms | 9,701 ms | 9,701 ms | 27.5 s | 7.7 |

A query with nothing else running took 566 to 1,071 ms.

## What this shows

- Uploads answer in under 70 ms in every run, because the reply no longer waits for
  embedding.
- Documents take longer to become searchable: 18% longer at the median without
  queries, and about twice as long while queries run all the time.
- Throughput on one machine is lower: about 15% without queries and 38 to 44%
  with them. Embedding is the bottleneck and already used every core. Workers
  on other machines should raise it, but that needs shared upload storage and
  was not measured.
- Workers first made queries slower. They now run at low priority, and Compose
  gives each two embedding threads. Queries get the CPU, uploads wait.

## Limits

- 12 documents a run, and at most one repeat, on a laptop that ran hot. Read
  differences under about 10% as noise.
- Query p95 comes from 17 to 60 queries. In the "before" runs, with 20, it is
  the slowest one, so the slowest is listed too.
- Every run has the same corpus text under a new title. `EMBEDDING_CACHE_PATH`
  must be unset, or later runs skip the embedding.
- One Redis run with a single worker and two threads did not finish in 200
  seconds with queries running, and is not listed.

## Crash test

`runs/crash-test.json`: 200 uploads, 4 workers, whole workers killed at random
until 80% of the jobs were done. It checks correctness, not speed: embeddings
are hashes with a 0.3 s pause. Most of the time is the wait until dead workers'
heartbeats run out.

## Reproduce

`runs/*.json` holds the output of each run. Start Postgres and Redis, then, with
`DATABASE_URL` and `REDIS_URL` set and no `EMBEDDING_CACHE_PATH`:

```bash
export RATE_LIMIT_PER_MINUTE=1000000 VECTOR_STORE=pgvector COLLECTION_NAME=bench JOB_QUEUE=redis
contextly --profile profiles/production.toml serve
EMBED_THREADS=2 contextly --profile profiles/production.toml worker   # once per worker; 0 with a single worker
python scripts/bench_ingest.py --label mine --documents 12 --pages 2 --uploaders 4 --idle-seconds 6
python scripts/bench_ingest.py --label mine --documents 12 --pages 2 --uploaders 4 --no-queries
python scripts/crash_test.py --documents 100   # starts its own server and workers
```

For the local queue, set `JOB_QUEUE=local` and start no worker.
