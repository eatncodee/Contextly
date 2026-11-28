# Kubernetes documentation corpus

- **Source:** https://github.com/kubernetes/website, `content/en/docs/concepts`
- **Commit:** `38552b318453cbf9e282f36262a6f163bb7a8017` (2026-11-27)
- **License:** Creative Commons Attribution 4.0 International (CC BY 4.0),
  https://creativecommons.org/licenses/by/4.0/. Copyright The Kubernetes Authors.
- **Changes:** Hugo front matter reduced to a title heading; shortcodes rewritten
  as plain Markdown (glossary tooltips to their text, feature-state badges to
  "Feature state: Kubernetes vX [state]", callouts to bold labels); link targets
  and images removed. Pages under 3 KB or over 40 KB, and `_index.md` stubs, are
  excluded. 147 pages.

Rebuild with `scripts/build_k8s_corpus.py` (instructions in its docstring).
