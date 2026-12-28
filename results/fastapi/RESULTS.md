# FastAPI benchmark

120 questions. [Metric definitions and combined results](../README.md).

| Profile | Pipeline | Chunks | Quality | Hit@5 | Recall@5 | MRR | nDCG@5 | Cite support | Answer F1 | Refusal acc | Near-miss refusal | False refusal | Errors | p50 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `production-gemini-35-lite` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · gemini | 1300 | 0.857 | 0.988 | 0.988 | 0.951 | 0.960 | 0.925 | 0.423 | 1.000 | 1.000 | 0.050 | 0.000 | 17582 |
| `production` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · extractive | 1300 | 0.694 | 0.988 | 0.988 | 0.951 | 0.960 | 0.492 | 0.140 | 0.900 | 0.833 | 0.188 | 0.000 | 8547 |
| `05-bge-dense` | fastembed/BAAI/bge-small-en-v1.5 · section · dense · none · extractive | 859 | 0.626 | 0.912 | 0.890 | 0.761 | 0.781 | 0.471 | 0.161 | 0.850 | 0.750 | 0.237 | 0.000 | 62 |
| `ci` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 859 | 0.617 | 0.950 | 0.942 | 0.835 | 0.856 | 0.410 | 0.146 | 0.750 | 0.583 | 0.200 | 0.000 | 7744 |
| `06-bge-hybrid` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · none · extractive | 859 | 0.612 | 0.925 | 0.908 | 0.807 | 0.822 | 0.419 | 0.148 | 0.775 | 0.625 | 0.212 | 0.000 | 57 |
| `07-heuristic-rerank` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · hybrid · extractive | 859 | 0.594 | 0.900 | 0.890 | 0.752 | 0.781 | 0.425 | 0.155 | 0.750 | 0.583 | 0.212 | 0.000 | 81 |
| `04-bm25` | local-hash · section · bm25 · none · extractive | 859 | 0.584 | 0.887 | 0.865 | 0.774 | 0.787 | 0.406 | 0.148 | 0.725 | 0.542 | 0.200 | 0.000 | 13 |
| `02-overlap` | local-hash · fixed-overlap · dense · none · extractive | 548 | 0.415 | 0.525 | 0.490 | 0.341 | 0.371 | 0.285 | 0.085 | 0.875 | 0.792 | 0.475 | 0.000 | 10 |
| `01-fixed` | local-hash · fixed · dense · none · extractive | 481 | 0.387 | 0.450 | 0.427 | 0.293 | 0.326 | 0.252 | 0.087 | 0.875 | 0.792 | 0.487 | 0.000 | 15 |
| `03-section` | local-hash · section · dense · none · extractive | 859 | 0.386 | 0.487 | 0.448 | 0.336 | 0.351 | 0.248 | 0.101 | 0.800 | 0.667 | 0.463 | 0.000 | 9 |
