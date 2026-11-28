# INC-003: Uncited model sentences received a citation they did not earn

- **Date:** 2026-11-27
- **Severity:** S1 (answers looked verified when they were not)
- **Detected by:** code review while designing the citation guard (Phase 5)

## Impact

When Gemini wrote a sentence without a citation, `_ensure_citations` appended
the label of the highest-ranked retrieved chunk to it. A hallucinated
sentence therefore reached the reader with a real-looking source, and the
`citations` list included that chunk as "used". The provenance the system
promises was manufactured for exactly the sentences that most needed
checking.

## Root cause

The function was written to satisfy the invariant "every sentence carries a
citation". It met the letter of the rule by patching the output instead of
treating a missing citation as a failure. Citations that named a chunk which
was never retrieved were also kept, because only exact label matches were
recognized and anything else was left in the text.

## Fix

`generation/guard.py` resolves each `[source | section | index]` against the
chunks retrieved for that question. Invented citations are removed and
reported. Uncited factual sentences are reported, never patched. The Gemini
generator re-asks once with the specific problems listed, and if the second
answer still fails, falls back to the extractive generator, which can only
quote retrieved text. The answer's `pipeline.guard` field records `ok`,
`retried`, or `fallback`.

## Guard

`tests/generation/test_guard.py` covers an invented chunk index, an uncited
sentence, and a citation whose section text drifted but whose source and
index are real. The benchmark reports `citation_validity` (cited chunks were
retrieved) and `citation_support` (cited chunks contain the gold evidence)
separately, so a fabricated citation lowers a tracked number.

## Lessons

Enforcing an invariant by rewriting output hides the failure the invariant
exists to catch. Verify, and on failure retry or degrade. Never paper over it.
