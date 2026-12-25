# Design log

Chronological record of decisions and production-readiness work for Contextly.

`docs/BLUEPRINT.md` stays the current design: what the system is supposed to do.
This file is where we write down what we decided, what we built, and what still
has to be production-ready. Fill entries in as that work happens.

Each entry should say when it happened, what was decided or changed, and how
it was checked.

## Entries

| When | Topic | Notes |
| --- | --- | --- |
| 2026-11-02 | Log opened | Created this file so later decisions and production-readiness work have one place to land. |
| 2026-12-25 | Background uploads | Uploads answer 202 and run as jobs. RQ over Celery: it is small, forks a child per job, and its worker already recovers lost jobs. RQ over a Postgres queue: Redis also carries the shared rate limit. A job's order is fixed when it is accepted, so workers may finish in any order. Redis is optional; the default queue is a thread. Measured in `results/ingest` on one laptop: slowest upload reply 35.6 s to 39 ms; throughput 12.3 to 10.4 documents a minute alone, and about 9 to 5.3 with constant queries, whose p95 fell from 5.8 s to 3.0 s. |
