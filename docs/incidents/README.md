# Incidents

Blameless write-ups of failures found while building or running Contextly.
Each one states the impact, the root cause, the fix, and the guard that keeps
it from coming back.

| ID | Date | Title | Guard |
| --- | --- | --- | --- |
| [INC-001](./INC-001-stale-virtualenv.md) | 2026-11-27 | Test suite collected zero tests on a fresh shell | CI builds the environment from `uv.lock` on every PR |
| [INC-002](./INC-002-reset-null-store.md) | 2026-11-27 | `reset()` left a live store pointing at `None` | Regression assertion in `tests/app/test_service.py` |

## Template

```markdown
# INC-NNN: title

- **Date:**
- **Severity:** S1 (data loss or wrong answers) / S2 (feature down) / S3 (developer friction)
- **Detected by:**

## Impact
## Timeline
## Root cause
## Fix
## Guard
## Lessons
```
