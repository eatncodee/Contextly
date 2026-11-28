# Kubernetes golden set

`golden.jsonl` holds 160 questions over the 147-page corpus in `corpus/`
(see `SOURCE.md` for provenance and license).

| Split | Count |
| --- | --- |
| Answerable | 128 (factual 22, definition 10, numeric 24, version 16, procedural 24, comparison 16, multi-hop 16) |
| Unanswerable | 32 (16 out-of-scope, 16 near-miss) |
| Difficulty (answerable) | easy 37, medium 59, hard 32 |
| Pages cited as evidence | 115 |

Each answerable item has a short gold answer and one or more
`{source, quote}` evidence entries. Every quote is an exact substring of its
source file, which `uv run contextly golden-check` enforces (CI runs it too).
Retrieval relevance is judged against the quote, not a chunk id, so the same
set scores any chunker.

**Near-miss** items are on-topic but ask for a detail no page states, and
each was grep-verified across the whole corpus. Some are traps: a nearby
page states a *different* number (for example a Lease duration for the API
server rather than the kubelet). Answering them is a hallucination.

Known limits: version questions quote the bare
`*Feature state: Kubernetes vX [state]*` line, so a page with several such
lines can credit the wrong chunk. A few quotes span single line breaks or
contain inline HTML exactly as the source does.

Authoring: drafted by four parallel LLM authors, one per corpus slice, under
fixed category and difficulty quotas, then validated mechanically.
