# Original Kubernetes benchmark

These results predate the December 28 expansion. They use the original
160 questions, 128 answerable and 32 unanswerable, over the same 147
Kubernetes pages. The complete 14-profile ladder, original Gemini run,
CI reference and threshold sweep remain here for comparison. Use
`git show 064f982:evals/k8s/golden.jsonl` to recover the labels.

The dev sweep selected the production threshold of 0.725. The expanded
evaluation keeps that setting fixed. The new benchmark includes prior
questions, so its scores describe the full benchmark and cannot be treated
as independent held-out performance.
