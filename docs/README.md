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
change. The other analysis documents below are historical snapshots from the
initial architecture review; their old module paths and readiness findings
must not be read as current state.

## Scope note

`ARCHITECTURE.md`, `CODE_MAP.md`, `PRODUCTION_READINESS.md`, and `ROADMAP.md`
describe commit `65d0d2c` on `main`. Their line references and findings belong
to that tree. They are retained as historical records; current code is under
`src/contextly/`, and current behavior is described in `docs/BLUEPRINT.md`.
