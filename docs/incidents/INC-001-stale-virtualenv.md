# INC-001: Test suite collected zero tests on a fresh shell

- **Date:** 2026-11-27
- **Severity:** S3 (developer friction, quality gate silently unusable)
- **Detected by:** first `uv run pytest` while starting the production rebuild

## Impact

`uv run pytest` failed during collection with 16 errors
(`ModuleNotFoundError: No module named 'contextly'` and a Starlette error
asking for `httpx2`). No test ran. A contributor who trusted the
documented command could not tell whether a change broke anything.

## Timeline

1. `uv run pytest` reported 16 collection errors.
2. `PYTHONNOUSERSITE=1 uv run python -m pytest` passed 47 tests, so the
   code was healthy and the environment was not.
3. `which -a pytest` resolved to `~/.local/bin/pytest`. That pytest imports a
   user-site Starlette that requires `httpx2`, and it does not see the
   project's editable install.
4. After `uv sync`, `.venv/bin/pytest` existed, but its shebang was
   `#!/home/.../Projects/MultiAgent_AI/.venv/bin/python`. The project had
   been renamed from `MultiAgent_AI` to `Contextly`, and the virtualenv
   moved with it.

## Root cause

Virtualenvs are not relocatable. Console scripts hard-code the absolute path
of the interpreter that created them. Moving the directory left every script
in `.venv/bin` pointing at an interpreter in another project, so `uv run`
fell through to the first `pytest` on `PATH`.

## Fix

Deleted `.venv` and ran `uv sync`. All 47 tests pass with `uv run pytest`.

## Guard

CI (`.github/workflows/ci.yml`) builds a fresh environment from `uv.lock` on
every pull request and runs ruff, mypy, and pytest. A broken local
environment can no longer hide a failing suite.

## Lessons

- After renaming or moving a Python project, recreate the virtualenv.
- A test command that "fails to collect" is an environment signal before it
  is a code signal. Check `which pytest` first.
