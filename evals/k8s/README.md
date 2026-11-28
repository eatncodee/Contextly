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
set scores any chunker: a chunk from the same source (or a listed
`alternatives` page that states the same fact) must contain an unbroken,
in-order run of at least max(half the quote, min(quote length, 8)) of its
words.

**Near-miss** items are on-topic but ask for a detail no page states, and
each was grep-verified across the whole corpus. Some are traps: a nearby
page states a *different* number (for example a Lease duration for the API
server rather than the kubelet). Answering them is a hallucination.

Version questions pair the `*Feature state: Kubernetes vX [state]*` line
with a sentence naming the feature, so another feature's badge on the same
page cannot earn credit. A few quotes contain inline HTML exactly as the
source does.

`changes/` records every repair with its reason. The 2026-11-28 audit
rewrote 65 items: feature-identifying version evidence, alternatives for
facts stated on several pages, minimal quotes that sibling sentences cannot
satisfy, gold answers trimmed to what the evidence says, one duplicate
replaced, and agent follow-ups that name their topic rewritten so they need
memory.

Authoring: drafted by four parallel LLM authors, one per corpus slice, under
fixed category and difficulty quotas, then validated mechanically.
