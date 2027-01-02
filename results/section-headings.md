# Section headings: quality before and after

All 15 profiles on `evals/k8s/golden.jsonl`, on GitHub runners, 2026-12-25. No
question ended in an error. Latency is left out and `ledger.json` is unchanged,
because the runners differ in speed from each other and from the ledger's machine.

- **Before:** `55b88b1`.
- **Headings:** `9f0dc17`. A heading with nothing under it is indexed.
- **Code blocks:** `6ce7812`. A line in a fenced code block is not a heading. The
  later commits on that branch split this corpus into exactly the same chunks.

Headings: quality is higher in 9 profiles and lower in 2, by 0.0008 on average.
Code blocks, compared with that: lower in 12 and higher in 3, by 0.0023 on
average, with more false refusals in 8 and fewer in 4. No metric here measures
the section named in a citation, which is what that change corrects.

| Profile | Quality: before → headings → code blocks | Recall: before → headings → code blocks | Citation support: before → headings → code blocks | False refusals: before → headings → code blocks | Chunks |
| --- | --- | --- | --- | --- | --- |
| 01-fixed | 0.3495 → 0.3443 → 0.3509 | 0.4023 → 0.3906 → 0.3919 | 0.2591 → 0.2500 → 0.2487 | 0.3750 → 0.3750 → 0.3594 | 1915 → 1920 → 1927 |
| 02-overlap | 0.3600 → 0.3625 → 0.3563 | 0.4310 → 0.4388 → 0.4310 | 0.2591 → 0.2604 → 0.2409 | 0.3672 → 0.3672 → 0.3594 | 2225 → 2229 → 2237 |
| 03-section | 0.3524 → 0.3591 → 0.3561 | 0.4258 → 0.4258 → 0.4297 | 0.2500 → 0.2500 → 0.2617 | 0.3438 → 0.3438 → 0.3438 | 3011 → 3052 → 2941 |
| 04-bm25 | 0.4758 → 0.4766 → 0.4780 | 0.7773 → 0.7773 → 0.7852 | 0.3372 → 0.3372 → 0.3359 | 0.1172 → 0.1172 → 0.1094 | 3011 → 3052 → 2941 |
| 05-bge-dense | 0.5287 → 0.5345 → 0.5278 | 0.8633 → 0.8594 → 0.8594 | 0.3984 → 0.3984 → 0.3854 | 0.1875 → 0.1875 → 0.1953 | 3011 → 3052 → 2941 |
| 06-bge-hybrid | 0.5079 → 0.5079 → 0.5070 | 0.8359 → 0.8359 → 0.8320 | 0.3555 → 0.3555 → 0.3503 | 0.1328 → 0.1328 → 0.1172 | 3011 → 3052 → 2941 |
| 07-heuristic-rerank | 0.5106 → 0.5061 → 0.5035 | 0.8359 → 0.8203 → 0.8359 | 0.3698 → 0.3737 → 0.3581 | 0.1328 → 0.1328 → 0.1484 | 3011 → 3052 → 2941 |
| 08-cross-encoder | 0.5486 → 0.5486 → 0.5489 | 0.8906 → 0.8906 → 0.8906 | 0.3594 → 0.3594 → 0.3659 | 0.1406 → 0.1406 → 0.1484 | 3011 → 3052 → 2941 |
| 09-cross-encoder-k40 | 0.5507 → 0.5507 → 0.5497 | 0.8945 → 0.8945 → 0.8984 | 0.3646 → 0.3646 → 0.3620 | 0.1328 → 0.1328 → 0.1484 | 3011 → 3052 → 2941 |
| 10-recursive | 0.5528 → 0.5532 → 0.5468 | 0.8984 → 0.8984 → 0.8984 | 0.3919 → 0.3919 → 0.3945 | 0.1484 → 0.1484 → 0.1562 | 2587 → 2594 → 2585 |
| 11-semantic | 0.5370 → 0.5375 → 0.5331 | 0.8802 → 0.8802 → 0.8841 | 0.3607 → 0.3607 → 0.3724 | 0.1406 → 0.1406 → 0.1406 | 3417 → 3422 → 3424 |
| 12-parent-child | 0.5737 → 0.5749 → 0.5725 | 0.9023 → 0.9023 → 0.9023 | 0.4909 → 0.4948 → 0.4883 | 0.1016 → 0.1016 → 0.1172 | 4872 → 4878 → 4865 |
| 13-section-small | 0.5417 → 0.5417 → 0.5351 | 0.8516 → 0.8516 → 0.8555 | 0.3333 → 0.3333 → 0.3333 | 0.1484 → 0.1484 → 0.1484 | 4369 → 4412 → 4321 |
| 14-multi-query | 0.5425 → 0.5457 → 0.5444 | 0.8906 → 0.8984 → 0.8984 | 0.3646 → 0.3646 → 0.3659 | 0.1328 → 0.1328 → 0.1484 | 3011 → 3052 → 2941 |
| production | 0.6077 → 0.6089 → 0.6079 | 0.9023 → 0.9023 → 0.9023 | 0.4792 → 0.4831 → 0.4805 | 0.1328 → 0.1328 → 0.1406 | 4872 → 4878 → 4865 |
