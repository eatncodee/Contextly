# INC-007: Large documents and large indexes failed on Chroma

- **Date:** 2026-12-26
- **Severity:** S2 (feature down)
- **Detected by:** uploading a 20 MB file, the most the API accepts, to a
  running server

## Impact

With the default store, an upload that made more than 5,461 chunks (about 6 MB
of text) was accepted with 202 and then failed with `internal_error`. Nothing
already indexed was lost.

Once an index held more than 32,766 chunks, from any number of documents,
listing documents and keyword search failed. So did deleting a source of that
size. pgvector was not affected.

## Root cause

Chroma limits how many chunks one call can write, and SQLite limits how many it
can read together with their metadata. `ChromaStore` did each in one call. The
tests used a handful of chunks, so they never came near either limit.

## Fix

- Writes go in batches of the size that Chroma reports.
- Reads over 32,766 chunks fetch the ids first, which has no such limit, and
  then the rows in batches, holding the write lock. Smaller reads stay one call.
- Several batches can fail half way. The rows that the write is about to change
  are saved first and put back, and the chunks it added are removed. On a full
  disk Chroma cannot undo either: part of the new document stays beside the old
  one, and chunks that both share may get the new ACL, until the source is
  uploaded again.

## Guard

`tests/indexing/test_source_versions.py` stores a document one chunk over the
real limit, compares every row after a write that failed at each batch, replaces
a document in the middle of a read, and checks that no read or write of the
store asks for more than one batch.

## Lessons

- Test the largest input that the API accepts, against a running server.
- The first fix only covered the write. Reading the document back afterwards
  showed the second limit.
- One call was also what kept a read consistent. Independent review found that
  reading in batches missed a document that was being replaced. When one step
  becomes several, ask what can happen between them.
