# Agent benchmark

220 conversations for the research agent, over both corpora
([Kubernetes](../k8s/README.md), [FastAPI](../fastapi/README.md)), in two
frozen splits:

| Group | What a pass needs | Development | Sealed |
| --- | --- | ---: | ---: |
| compound | both questions in one message answered | 30 | 25 |
| mixed | one question answered, the other declined by name | 30 | 25 |
| follow-up | a second turn that needs the first, answered | 30 | 25 |
| follow-up-decline | the first turn answered, the second declined | 30 | 25 |
| **Total** | | **120** | **100** |

- `development.jsonl` is for building and tuning. It reuses some public
  golden questions.
- `sealed.jsonl.gz` is for one final check of a finished change. **Never open,
  decompress, search, or print it**, and never tune on its totals. It is
  gzipped so that a search of the repository cannot show it by accident. That
  is a guard against accidents, not encryption.

## Run it

```bash
uv sync --extra local --extra agent
uv run contextly agent-eval --split development --out results/agent/development.json
uv run contextly agent-eval --split sealed --out results/agent/sealed.json
```

The run is offline: it uses the production profile (or `--profile`) over the
code's defaults, ignores the environment and `.env`, uses the heuristic
planner, and rejects a profile that needs a hosted model. The only download is
the two local models, once, into `~/.cache/contextly/models`. JSON goes to
stdout and progress to stderr. The command exits with an error, and prints no
JSON, when a split file does not match its sha256 or a page fails to index. A
low score is not an error.

## Output

| Key | Meaning |
| --- | --- |
| `report_version`, `scorer_version` | Compare reports only when both match |
| `split`, `sealed`, `tasks_sha256` | What was run |
| `profile`, `planner` | How it was run |
| `total`, `groups.<kind>` | The totals below, for all tasks and per group |
| `tasks` | Development only: `id`, `corpus`, `kind`, `passed`, `checks`, `answer`, `trace` per task |

Each totals object holds `tasks`, `passed`, `pass_rate`, `ci95` (Wilson), and
these diagnostics. A share is `null` when no task in the group could show it.

| Key | Share of | Meaning |
| --- | --- | --- |
| `evidence_cited` | tasks with an answerable part | every labelled quote is covered by a citation |
| `facts_stated` | the same | every labelled fact is stated in a claim that cites the evidence |
| `false_refusal` | the same | an answerable part was declined |
| `missed_decline` | tasks with an unanswerable part | it was not declined, or was answered as well |
| `unsupported_answer` | all tasks | a claim says something its cited passage does not |
| `invalid_citation` | all tasks | a cited passage is not in the page it names, or is over 600 words |
| `setup_refused`, `too_long`, `tool_errors` | counts | first turn refused before a decline; over 300 words per question; a research step crashed |
| `avg_answer_words` | | rises when an answer is padded |

## How an answer is scored

[`scoring.py`](../../src/contextly/agent/scoring.py) uses rules only, no
model, and does not trust the agent. A task passes when every check above is
clean. `missed_decline` and `unsupported_answer` are separate on purpose: the
older `hallucination_rate` in `results/agent.json` counted missed declines and
never read what the answer said.

A decline is the exact refusal, or a line starting "The indexed documents do
not contain information about:" that names at least 80% of the question's
content words. A claim is supported when its cited passage holds all its
numbers and at least 60% of its content words; a near-copy of a passage
sentence must also keep its negation.

Known limits: a wrong claim built from the passage's own words can pass
the support check, so the labelled facts carry correctness. A correct answer
in words the label did not foresee fails. Wrong but true-to-the-page extra
sentences are allowed. The labels were written and checked by LLM agents.

## Task format

One JSON object per line: `id`, `corpus`, `kind`, and `turns`. A turn has the
user's `message` and its `parts`; only the last turn is scored in full. A part
has a `question` (a verbatim piece of the message), `answerable`, and, when
answerable, `answer`, `evidence` (as in the golden sets), and `facts`: a list
of facts, each a list of accepted wordings. Tests check every quote, label and
hash (`tests/agent/test_benchmark.py`).

## Provenance

Four LLM agents that had not seen the agent's code or results wrote the
tasks, one per corpus and split. The sealed authors worked from the corpus
pages alone, and a second pair of agents checked their labels. No sealed
question shares 60% or more of its content words with a public one.
