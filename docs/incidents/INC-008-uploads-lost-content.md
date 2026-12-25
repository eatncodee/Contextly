# INC-008: Uploads lost content and reported success

- **Date:** 2026-12-26
- **Severity:** S1 (data loss)
- **Detected by:** uploading a blank page over an indexed document

## Impact

- Uploading a file with no text (a scanned PDF, an empty file, a heading alone)
  under the name of an indexed document removed that document. The job ended as
  `succeeded` with 0 chunks.
- Tables in DOCX files were never indexed, so questions about them were
  declined as if the document did not say.

## Root cause

An empty list of chunks was treated like any other, so replacing a source with
it was a delete. The DOCX loader read `document.paragraphs`, which leaves out
tables.

## Fix

- A file that gives no chunks fails with `no_text`, and the document already
  indexed stays.
- Tables are read where they stand in the document, one line per row.
- `INGEST_REVISION` is 2, so uploading the same file again indexes it instead
  of answering `unchanged`. Documents indexed before this keep missing their
  tables until they are uploaded again.

## Guard

`tests/jobs/test_runner.py` uploads five kinds of file without text over a
document. `tests/ingestion/test_loaders.py` checks table text, its order, and
that no row is taken for a heading.

## Lessons

- When input is dropped, say so. Zero chunks was in the result, but nobody
  looks for a problem in a success.
