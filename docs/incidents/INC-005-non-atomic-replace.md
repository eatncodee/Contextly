# INC-005: A crash while re-ingesting a document could delete it

- **Date:** 2026-12-25
- **Severity:** S1 (data loss)
- **Detected by:** design review for running ingestion in separate worker processes

## Impact

No loss is known to have happened. Reproduced on `main` at `c1cc38f`: a
process killed while re-ingesting a one-chunk document left zero chunks, so
the document could no longer be found and nothing recorded that it was gone.
Two related faults were found at the same time:

- Two processes ingesting one source could each keep their own version.
- Processes opening a new pgvector collection together failed with
  `UniqueViolation` in 4 of 5 rounds of 6 simultaneous opens.

## Root cause

Replacing a source was two transactions, a delete and then an insert, ordered
by a lock that existed only inside one process. "Last writer wins" also meant
the last to finish, not the last uploaded, so a slow or retried ingest could
overwrite a newer document or bring back a deleted one. `CREATE ... IF NOT
EXISTS` in Postgres does not protect against another session creating the same
object at the same time.

## Fix

- `VectorIndex.replace_source` checks the ACL, deletes, inserts, and records the
  version in one Postgres transaction, under an advisory lock on the source
  that every process shares.
- Each upload and each delete takes a number from `next_version()`. A write
  with a lower number than the one recorded is reported as `superseded`.
- A delete takes its number when it is requested, before it waits for anything.
  The first version took it after the wait, so it discarded uploads accepted in
  the meantime. Review caught this before release.
- Opening and resetting a collection each run in one transaction.
- Deleting a source with an empty name does nothing. It used to match every
  document the caller could read.
- Chroma has no transactions: it writes the new chunks before removing the old
  ones, and only one process may write to a Chroma directory.

## Guard

`tests/indexing/test_source_versions.py` runs one contract against both
stores. On Postgres it also kills a process with `SIGKILL` between the delete
and the insert, races four processes on one source, and opens new collections
from six connections at once. CI runs it against a Postgres service.

## Lessons

A lock inside one process hides ordering and atomicity faults until a second
process exists. Put both guarantees in the store.
