# Documentation

This folder holds the design record and the analysis of the current codebase.
Start with `BLUEPRINT.md` if you are about to change behavior; start with
`ARCHITECTURE.md` if you are trying to understand what exists today.

| File | Answers |
| --- | --- |
| [`BLUEPRINT.md`](./BLUEPRINT.md) | What the system is *supposed* to do. The living design record. Authoritative for invariants and the metadata schema. |
| [`ARCHITECTURE.md`](./ARCHITECTURE.md) | How the code actually does it. Component, sequence, and state diagrams with file-level traceability. |
| [`CODE_MAP.md`](./CODE_MAP.md) | Where every file, class, and function lives, what calls it, and how big it is. |
| [`PRODUCTION_READINESS.md`](./PRODUCTION_READINESS.md) | How the current code compares to production RAG practice, with severity, evidence, and a fix for each gap. |
| [`ROADMAP.md`](./ROADMAP.md) | What to build next, in dependency order, with acceptance criteria. |

## How these documents relate

`BLUEPRINT.md` is normative. If code and blueprint disagree, one of them is a
bug. `ARCHITECTURE.md` and `CODE_MAP.md` are descriptive: they record what the
code does, including where it departs from the blueprint.
`PRODUCTION_READINESS.md` is the gap list between "works" and "operable".
`ROADMAP.md` turns that gap list into an order of work.

## Keeping them current

`AGENTS.md` requires `BLUEPRINT.md` to change in the same commit as a behavior
change. Treat these rules for the rest:

1. A change to a module's public surface updates `CODE_MAP.md`.
2. A change to a data flow, an entry point, or the metadata schema updates
   `ARCHITECTURE.md`.
3. Closing a finding in `PRODUCTION_READINESS.md` moves it to that file's
   "Closed" table with the commit that closed it, rather than deleting it.
4. A roadmap item that ships gets its acceptance criteria copied into the
   blueprint's action log.

## Scope note

Everything here describes commit `65d0d2c` on `main`. Line references were
verified against that tree with `uv run pytest` at 15 passing tests.
