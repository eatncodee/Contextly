# FastAPI golden set

This benchmark uses a [pinned snapshot](SOURCE.md) of the English FastAPI
tutorial and advanced guides. Index the 64 pages in `corpus/` separately
from Kubernetes. Each page supplies primary evidence for at least one item.

| Questions | Count | Breakdown |
| --- | ---: | --- |
| Answerable | 80 | 33 factual, 22 procedural, 9 multi-hop, 6 comparison, 4 numeric, 4 version, 2 definition |
| Answerable by difficulty | 80 | 32 easy, 30 medium, 18 hard |
| Unanswerable | 40 | 24 near-misses, 16 out-of-scope |

The questions and short reference answers were drafted by an LLM from the
snapshot. F-001 through F-064 target one page each. F-065 through F-080 add
comparisons, multi-passage questions and follow-up topics. The labels use
the [same evidence rules as Kubernetes](../k8s/README.md). CI verifies
verbatim quotes, including alternatives. This checks textual provenance.
It cannot prove semantic correctness or the absence of an answer.

For the refusal cases, searches across the snapshot and inspection of nearby
passages distinguish missing details from related facts. For example, the file
upload guide describes when spooling happens but gives no byte threshold.
The form parser's 1 MiB default applies to a text field. The SSE guide
specifies a 15-second keep-alive interval but gives no default reconnection
delay. F-U25 through F-U40 ask about other products or private decisions.

Run from the repository root after installing the local extra. Use a separate
ledger because profile names are reused across corpora.

```bash
uv run --no-sync contextly golden-check --corpus evals/fastapi/corpus --golden evals/fastapi/golden.jsonl
uv run --no-sync contextly bench profiles/production.toml --corpus evals/fastapi/corpus --golden evals/fastapi/golden.jsonl --ledger results/fastapi/ledger.json
```

See the [FastAPI results](../../results/fastapi/RESULTS.md).
