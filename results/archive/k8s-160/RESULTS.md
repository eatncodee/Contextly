# Historical Kubernetes results, 160 questions

See [the original benchmark notes](README.md) for the dataset revision.

| Profile | Pipeline | Chunks | Quality | Hit@5 | Recall@5 | MRR | nDCG@5 | Cite support | Answer F1 | Refusal acc | Near-miss refusal | False refusal | Errors | p50 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `production-gemini` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · gemini | 4872 | 0.821 | 0.938 | 0.902 | 0.862 | 0.864 | 0.807 | 0.535 | 1.000 | 1.000 | 0.078 | 0.000 | 4143 |
| `production` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · extractive | 4872 | 0.608 | 0.938 | 0.902 | 0.862 | 0.864 | 0.479 | 0.201 | 0.594 | 0.188 | 0.133 | 0.000 | 1397 |
| `12-parent-child` | fastembed/BAAI/bge-small-en-v1.5 · parent-child · hybrid · cross-encoder · extractive | 4872 | 0.574 | 0.938 | 0.902 | 0.862 | 0.864 | 0.491 | 0.207 | 0.406 | 0.062 | 0.102 | 0.000 | 1493 |
| `10-recursive` | fastembed/BAAI/bge-small-en-v1.5 · recursive · hybrid · cross-encoder · extractive | 2587 | 0.553 | 0.922 | 0.898 | 0.800 | 0.817 | 0.392 | 0.205 | 0.469 | 0.188 | 0.148 | 0.000 | 4180 |
| `09-cross-encoder-k40` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 3011 | 0.551 | 0.914 | 0.894 | 0.812 | 0.828 | 0.365 | 0.213 | 0.469 | 0.188 | 0.133 | 0.000 | 2220 |
| `08-cross-encoder` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 3011 | 0.549 | 0.914 | 0.891 | 0.814 | 0.826 | 0.359 | 0.210 | 0.469 | 0.188 | 0.141 | 0.000 | 1073 |
| `14-multi-query` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 3011 | 0.542 | 0.914 | 0.891 | 0.806 | 0.822 | 0.365 | 0.214 | 0.438 | 0.125 | 0.133 | 0.000 | 2916 |
| `13-section-small` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · cross-encoder · extractive | 4369 | 0.542 | 0.906 | 0.852 | 0.771 | 0.775 | 0.333 | 0.221 | 0.531 | 0.250 | 0.148 | 0.000 | 1917 |
| `11-semantic` | fastembed/BAAI/bge-small-en-v1.5 · semantic · hybrid · cross-encoder · extractive | 3417 | 0.537 | 0.930 | 0.880 | 0.766 | 0.786 | 0.361 | 0.209 | 0.469 | 0.188 | 0.141 | 0.000 | 2418 |
| `05-bge-dense` | fastembed/BAAI/bge-small-en-v1.5 · section · dense · none · extractive | 3011 | 0.528 | 0.883 | 0.863 | 0.690 | 0.735 | 0.398 | 0.221 | 0.469 | 0.125 | 0.195 | 0.000 | 17 |
| `07-heuristic-rerank` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · hybrid · extractive | 3011 | 0.509 | 0.852 | 0.828 | 0.692 | 0.726 | 0.370 | 0.215 | 0.438 | 0.125 | 0.133 | 0.000 | 42 |
| `06-bge-hybrid` | fastembed/BAAI/bge-small-en-v1.5 · section · hybrid · none · extractive | 3011 | 0.508 | 0.859 | 0.836 | 0.699 | 0.737 | 0.355 | 0.212 | 0.438 | 0.125 | 0.133 | 0.000 | 32 |
| `04-bm25` | local-hash · section · bm25 · none · extractive | 3011 | 0.476 | 0.797 | 0.777 | 0.659 | 0.686 | 0.337 | 0.199 | 0.406 | 0.062 | 0.117 | 0.000 | 10 |
| `02-overlap` | local-hash · fixed-overlap · dense · none · extractive | 2225 | 0.357 | 0.461 | 0.427 | 0.312 | 0.333 | 0.251 | 0.139 | 0.656 | 0.375 | 0.367 | 0.000 | 5 |
| `03-section` | local-hash · section · dense · none · extractive | 3011 | 0.355 | 0.453 | 0.434 | 0.311 | 0.340 | 0.253 | 0.152 | 0.625 | 0.312 | 0.344 | 0.000 | 5 |
| `01-fixed` | local-hash · fixed · dense · none · extractive | 1915 | 0.349 | 0.422 | 0.402 | 0.285 | 0.319 | 0.259 | 0.143 | 0.656 | 0.438 | 0.367 | 0.000 | 5 |
