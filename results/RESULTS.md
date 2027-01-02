# Kubernetes benchmark

200 questions. [Metric definitions and combined results](README.md).

| Profile | Pipeline | Chunks | Quality | Hit@5 | Recall@5 | MRR | nDCG@5 | Cite support | Answer F1 | Refusal acc | Near-miss refusal | False refusal | Errors | p50 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `production-gemini-35-lite` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · gemini | 4872 | 0.829 | 0.944 | 0.916 | 0.864 | 0.871 | 0.840 | 0.524 | 1.000 | 1.000 | 0.062 | 0.000 | 7829 |
| `production` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · extractive | 4872 | 0.624 | 0.944 | 0.916 | 0.864 | 0.871 | 0.491 | 0.199 | 0.650 | 0.333 | 0.131 | 0.000 | 2205 |
| `ci` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 3011 | 0.568 | 0.925 | 0.909 | 0.827 | 0.843 | 0.394 | 0.209 | 0.500 | 0.191 | 0.138 | 0.000 | 5898 |
| `05-bge-dense` | fastembed/BAAI/bge-small-en-v1.5 · section · dense · none · extractive | 3011 | 0.548 | 0.875 | 0.859 | 0.688 | 0.732 | 0.422 | 0.219 | 0.550 | 0.238 | 0.181 | 0.000 | 16 |
| `06-bge-hybrid` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · none · extractive | 3011 | 0.528 | 0.875 | 0.856 | 0.717 | 0.755 | 0.387 | 0.207 | 0.475 | 0.143 | 0.125 | 0.000 | 30 |
| `07-heuristic-rerank` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · hybrid · extractive | 3011 | 0.522 | 0.856 | 0.838 | 0.703 | 0.738 | 0.390 | 0.206 | 0.475 | 0.143 | 0.138 | 0.000 | 45 |
| `04-bm25` | local-hash · section · bm25 · none · extractive | 3011 | 0.504 | 0.825 | 0.809 | 0.690 | 0.718 | 0.375 | 0.196 | 0.450 | 0.095 | 0.113 | 0.000 | 11 |
| `02-overlap` | local-hash · fixed-overlap · dense · none · extractive | 2225 | 0.380 | 0.481 | 0.454 | 0.332 | 0.356 | 0.287 | 0.151 | 0.675 | 0.381 | 0.350 | 0.000 | 5 |
| `01-fixed` | local-hash · fixed · dense · none · extractive | 1915 | 0.370 | 0.425 | 0.409 | 0.297 | 0.329 | 0.271 | 0.147 | 0.725 | 0.524 | 0.375 | 0.000 | 5 |
| `03-section` | local-hash · section · dense · none · extractive | 3011 | 0.369 | 0.463 | 0.447 | 0.320 | 0.350 | 0.276 | 0.154 | 0.650 | 0.333 | 0.331 | 0.000 | 5 |
