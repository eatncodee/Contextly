# Incidents

Blameless write-ups of failures found while building or running Contextly.
Each one states the impact, the root cause, the fix, and the guard that keeps
it from coming back.

| ID | Date | Title | Guard |
| --- | --- | --- | --- |
| [INC-001](./INC-001-stale-virtualenv.md) | 2026-11-27 | Test suite collected zero tests on a fresh shell | CI builds the environment from `uv.lock` on every PR |
| [INC-002](./INC-002-reset-null-store.md) | 2026-11-27 | `reset()` left a live store pointing at `None` | Regression assertion in `tests/app/test_service.py` |
| [INC-003](./INC-003-fabricated-citations.md) | 2026-11-27 | Uncited model sentences received a citation they did not earn | Citation guard with retry and extractive fallback; `citation_support` tracked |
| [INC-004](./INC-004-lost-benchmark-run.md) | 2026-11-28 | A 66-minute benchmark run left no results | Per-profile ledger checkpoints, `bench --resume`, content-addressed embedding cache |
| [INC-005](./INC-005-non-atomic-replace.md) | 2026-12-25 | A crash while re-ingesting a document could delete it | Store contract and `SIGKILL` tests in `tests/indexing/test_source_versions.py` |
| [INC-006](./INC-006-jobs-lost-inside-the-queue.md) | 2026-12-25 | The queue library could lose an accepted upload | Lost-state and outage tests in `tests/jobs/test_redis_queue.py`; `scripts/crash_test.py` fails on too few kills |
| [INC-007](./INC-007-chroma-scan.md) | 2026-12-29 | Hybrid retrieval at 100K records exceeded SQLite's variable limit | Paged Chroma reads and a filtered scan test |
| [INC-008](./INC-008-uploads-lost-content.md) | 2026-12-26 | Uploads lost content and reported success | Files without text in `tests/jobs/test_runner.py`; DOCX tables in `tests/ingestion/test_loaders.py` |
| [INC-009](./INC-009-chroma-size-limits.md) | 2026-12-26 | Large documents and large indexes failed on Chroma | Size and half-way failure tests in `tests/indexing/test_source_versions.py` |

## Template

```markdown
# INC-NNN: title

- **Date:**
- **Severity:** S1 (data loss or wrong answers) / S2 (feature down) / S3 (developer friction)
- **Detected by:**

## Impact
## Timeline
## Root cause
## Fix
## Guard
## Lessons
```
