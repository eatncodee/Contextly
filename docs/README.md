# Documentation

| File | Answers |
| --- | --- |
| [`VISION.md`](./VISION.md) | Where Contextly is going: principles, target pipeline, phase roadmap. |
| [`BLUEPRINT.md`](./BLUEPRINT.md) | What the system does today. Authoritative for invariants and the metadata schema. |
| [Benchmark results](../results/README.md) | Corpus sizes, retrieval, citation and refusal scores, and reproduction steps. |
| [Performance](../results/performance/README.md) | Query latency, search throughput, memory use and indexing speed at 1K, 10K and 100K records. |
| [`HIGHLIGHTS.md`](./HIGHLIGHTS.md) | Engineering decisions, failure cases and interview notes. |
| [`DESIGN_LOG.md`](./DESIGN_LOG.md) | Dated decisions and why they were made. |
| [`incidents/`](./incidents/) | Blameless write-ups of failures, with the guard added for each. |
| [`archive/`](./archive/) | Historical review of commit `65d0d2c`. Paths and findings predate the current package and are not current state. |

`BLUEPRINT.md` is normative: if code and blueprint disagree, one of them is a
bug. Change it in the same commit as the behavior.
