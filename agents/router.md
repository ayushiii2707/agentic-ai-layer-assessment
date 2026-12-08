# Router

Sends each task to the role, files and branch that own it, so changes stay small and reviewable.

| Task | Role | Files | Branch prefix | Must also pass |
|------|------|-------|---------------|----------------|
| Evidence for a decision | researcher | ADR *Context* and *Alternatives considered* | (with the decision) | link check |
| A design decision | builder | `docs/adr/`, `docs/assumptions.md` | `docs/` | consistency review |
| An input or output contract | builder | `contracts/` (schema, examples, tests together) | `feat/` or `fix/` | contract suite |
| A diagram | builder | `diagrams/src/flows.py` or `component.svg` + `component.mmd` | `docs/` | diagram suite, render check |
| A claim about behaviour | builder | `verification/` scenario | `test/` or with the decision | verification suite |
| A number | builder | `verification/capacity.py`, `docs/capacity.md` | with the decision | capacity test |
| Repository tooling | builder | `Makefile`, `scripts/`, `.github/`, `agents/settings.json` | `chore/`, `build/`, `ci/` | full check |
| A review | reviewer | none, findings only | none | none |
| Recording a stage | planner | `agents/memory.md` | with the stage | link check |

**Rules**

- A task that touches two rows is two commits, in the order of the table's dependencies:
  evidence, then decision, then contract, then diagram and model, then numbers, then prose.
- `main` is never a working branch.
