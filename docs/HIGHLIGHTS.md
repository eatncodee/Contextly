# Questions about the design

Short answers to the questions people ask about Contextly. Every feature, number, improvement and limit is in
[PROJECT.md](PROJECT.md), so results are not repeated here.

- **How do you know the citations are real?** Each one must name a passage that was retrieved for that question. An
  invented citation is removed and the model is asked once more. If the answer still fails, it is replaced by quotes.
  See [what the guard did](PROJECT.md#what-the-citation-guard-did).
- **What does refusing cost?** Some answerable questions are declined too. Read both numbers together in
  [the main benchmark](PROJECT.md#the-main-benchmark).
- **Why filter inside the vector store?** Filtering after the search can leave too few results, and every caller would
  have to remember it.
- **Why label evidence with quotes and not chunk ids?** A new chunker changes every id. The quote stays the same. The
  price is a text-match rule that had to be tuned and audited.
- **Why join search lists by rank?** Vector similarity and BM25 are on different scales, and ranks need no calibration.
- **Why does everything run offline?** The tests and the quality gate then need no key and cost nothing to call.
  Results with a hosted model are a separate profile.
- **Why give a quoted answer when the model fails?** The user still gets something true and cited.
- **How do you stop quality from dropping?** CI runs the offline benchmark on each pull request. A tracked score may not
  get worse by more than 0.02. Changing the baseline needs a reason in the pull request.
- **Does memory help the agent?** It did in a small test, and it also caused one more wrong answer. The test is
  [too small to prove it](PROJECT.md#the-agent).
- **What would you fix next?** The questions that lose evidence between the 40 candidates and the top five. Most often
  they need several passages. See [where questions were lost](PROJECT.md#where-the-hosted-run-lost-questions).
