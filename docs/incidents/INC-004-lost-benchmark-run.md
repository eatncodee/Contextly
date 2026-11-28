# INC-004: A 66-minute benchmark run left no results

- **Date:** 2026-11-28
- **Severity:** S2 (an hour of compute and the strategy-ladder evidence lost)
- **Detected by:** resuming work after the agent session that launched the run ended

## Impact

`contextly bench profiles/ladder/*.toml` had scored 11 of 14 profiles (the
best reached quality 0.551) when the process ended with the session that
started it. `results/ledger.json` did not exist: nothing had been written.
Only the progress lines on stderr showed that anything had happened.

## Root cause

The CLI collected every profile's run in memory and wrote the ledger once,
after the last profile. A benchmark is hours of CPU (the semantic chunker's
index alone took 23 minutes), so "write at the end" made every interruption
lose all completed work. Each re-run also re-embedded the whole corpus for
each index configuration, so a restart cost as much as the original run.

## Fix

- `run_benchmark` takes an `on_run` callback. The CLI upserts each profile's
  ledger row, `RESULTS.md`, and per-item details as soon as that profile
  finishes.
- Rows record a hash of the profile file. `bench --resume` skips profiles
  already recorded for the same profile and dataset fingerprint.
- `CachedEmbedder` (`indexing/cache.py`) stores vectors by model and SHA-256
  of the text. A re-run makes no embedding calls for text it has seen.
  `bench`, `gate`, and `agent-eval` use `.contextly/embeddings.db` by default.

## Guard

`tests/indexing/test_embedding_cache.py` proves a second pass makes zero
embedding calls and returns identical vectors. The checkpoint callback runs
for every profile, so the longest possible loss is one profile.

## Lessons

Long jobs checkpoint per unit of work and can resume. "Progress preserved"
applies to eval infrastructure as much as to agents.
