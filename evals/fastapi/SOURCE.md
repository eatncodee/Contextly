# FastAPI documentation snapshot

The [English FastAPI guides](https://github.com/fastapi/fastapi/tree/daed8bb9bb6b89cfff877aa7014fe82d6352add1/docs/en/docs)
come from commit `daed8bb9bb6b89cfff877aa7014fe82d6352add1`.
The [upstream MIT license](LICENSE) applies to this corpus.

The snapshot includes 64 Markdown pages from the tutorial and advanced
guides. The builder skips index pages and selects files from 2,750 through
40,000 bytes before cleaning. It removes external example includes, callout
markers, screenshot tags, heading anchors and Markdown link destinations. It keeps inline
examples. Evidence refers to the cleaned files and excludes material that
only appears in external Python examples.

To reproduce from the repository root in a fresh temporary directory, run

```bash
work=$(mktemp -d)
git clone --filter=blob:none --no-checkout https://github.com/fastapi/fastapi.git "$work/site"
git -C "$work/site" checkout daed8bb9bb6b89cfff877aa7014fe82d6352add1 -- docs/en/docs/tutorial docs/en/docs/advanced LICENSE
python3 scripts/build_fastapi_corpus.py "$work/site" "$work/corpus"
diff -r evals/fastapi/corpus "$work/corpus"
diff evals/fastapi/LICENSE "$work/site/LICENSE"
```
