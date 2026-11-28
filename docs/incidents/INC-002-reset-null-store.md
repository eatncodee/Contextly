# INC-002: `reset()` left a live store pointing at `None`

- **Date:** 2026-11-27
- **Severity:** S2 (feature down until process restart)
- **Detected by:** recorded in the 2026-10-31 architecture review, left open, and flagged again by mypy on its first run

## Impact

After `ProductionRAG.reset()`, any later `query` or `ingest` on the same
object raised `AttributeError: 'NoneType' object has no attribute ...`. In
the long-running HTTP server, an operator reset made the index unusable until
a restart.

## Root cause

`ChromaStore.reset()` set `self.client` and `self.collection` to `None` after
deleting the directory, and nothing reopened them. The existing test built a
*new* `ProductionRAG` after the reset, so it never touched the stale
instance.

## Fix

`client` and `collection` are now properties that reconnect lazily. After a
reset, the directory stays deleted (the CLI contract) until the next call,
which opens an empty HNSW collection.

## Guard

`tests/app/test_service.py::test_reset_clears_later_queries` now queries the
same instance after the reset. mypy runs in CI, so assigning `None` to a
non-optional attribute fails the build.

## Lessons

A test that rebuilds the object under test can hide lifecycle bugs. Exercise
the instance that callers actually hold.
