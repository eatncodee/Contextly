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

- A file whose chunks hold no letter or digit fails with `no_text`, and the
  document already indexed stays.
- Tables are read where they stand in the document, one line per row. Text in
  content controls and tracked insertions is read too.
- `INGEST_REVISION` went up, so uploading the same file again indexes it instead
  of answering `unchanged`. Documents indexed before this keep missing their
  tables until they are uploaded again.

## Guard

`tests/jobs/test_runner.py` uploads seven kinds of file without text over a
document, and fails when what is stored for its sample files changes without a
new `INGEST_REVISION`. `tests/ingestion/test_loaders.py` checks table text, its
order, merged cells, and that no row is taken for a heading.

A heading with nothing under it was dropped in the same way ("1. Refunds take
30 days"). It is now indexed, checked by
`test_a_heading_with_nothing_under_it_is_indexed`. The evaluation corpus had 47.

## Lessons

- When input is dropped, say so. Zero chunks was in the result, but nobody
  looks for a problem in a success.
- The first fix used `row.cells` from python-docx. Independent review found that
  a 40 KB file with one tall merged cell then blocked the queue for minutes.
  Time new parsing code on hostile input, not only on correct input.
