# Section headings: quality before and after

All 15 profiles on `evals/k8s/golden.jsonl`, on GitHub runners, 2026-12-25. No
question ended in an error. Latency is left out and `ledger.json` is unchanged,
because the runners differ in speed from each other and from the ledger's machine.

- **Before:** `55b88b1`.
- **Headings:** `9f0dc17`. A heading with nothing under it is indexed.

| Profile | Quality: before → headings | Recall: before → headings | Citation support: before → headings | False refusals: before → headings | Chunks |
| --- | --- | --- | --- | --- | --- |
| 01-fixed | 0.3495 → 0.3443 | 0.4023 → 0.3906 | 0.2591 → 0.2500 | 0.3750 → 0.3750 | 1915 → 1920 |
| 02-overlap | 0.3600 → 0.3625 | 0.4310 → 0.4388 | 0.2591 → 0.2604 | 0.3672 → 0.3672 | 2225 → 2229 |
| 03-section | 0.3524 → 0.3591 | 0.4258 → 0.4258 | 0.2500 → 0.2500 | 0.3438 → 0.3438 | 3011 → 3052 |
| 04-bm25 | 0.4758 → 0.4766 | 0.7773 → 0.7773 | 0.3372 → 0.3372 | 0.1172 → 0.1172 | 3011 → 3052 |
| 05-bge-dense | 0.5287 → 0.5345 | 0.8633 → 0.8594 | 0.3984 → 0.3984 | 0.1875 → 0.1875 | 3011 → 3052 |
| 06-bge-hybrid | 0.5079 → 0.5079 | 0.8359 → 0.8359 | 0.3555 → 0.3555 | 0.1328 → 0.1328 | 3011 → 3052 |
| 07-heuristic-rerank | 0.5106 → 0.5061 | 0.8359 → 0.8203 | 0.3698 → 0.3737 | 0.1328 → 0.1328 | 3011 → 3052 |
| 08-cross-encoder | 0.5486 → 0.5486 | 0.8906 → 0.8906 | 0.3594 → 0.3594 | 0.1406 → 0.1406 | 3011 → 3052 |
| 09-cross-encoder-k40 | 0.5507 → 0.5507 | 0.8945 → 0.8945 | 0.3646 → 0.3646 | 0.1328 → 0.1328 | 3011 → 3052 |
| 10-recursive | 0.5528 → 0.5532 | 0.8984 → 0.8984 | 0.3919 → 0.3919 | 0.1484 → 0.1484 | 2587 → 2594 |
| 11-semantic | 0.5370 → 0.5375 | 0.8802 → 0.8802 | 0.3607 → 0.3607 | 0.1406 → 0.1406 | 3417 → 3422 |
| 12-parent-child | 0.5737 → 0.5749 | 0.9023 → 0.9023 | 0.4909 → 0.4948 | 0.1016 → 0.1016 | 4872 → 4878 |
| 13-section-small | 0.5417 → 0.5417 | 0.8516 → 0.8516 | 0.3333 → 0.3333 | 0.1484 → 0.1484 | 4369 → 4412 |
| 14-multi-query | 0.5425 → 0.5457 | 0.8906 → 0.8984 | 0.3646 → 0.3646 | 0.1328 → 0.1328 | 3011 → 3052 |
| production | 0.6077 → 0.6089 | 0.9023 → 0.9023 | 0.4792 → 0.4831 | 0.1328 → 0.1328 | 4872 → 4878 |
