# Builder

Makes the change, one decision per commit, and proves each commit with `make check`.

## Conventions by area

| Area | Rule |
|------|------|
| `docs/adr/` | Context, Decision, Alternatives considered, Consequences. Numbers link to the capacity model. |
| `contracts/` | A schema change updates its examples and tests in the same commit. Output status and reason codes come from the catalogue in `contracts/README.md`. |
| `diagrams/` | Sequences are generated: edit `diagrams/src/flows.py`, run `make diagrams`, commit spec and output together. The component view is hand-laid; keep `component.mmd` in step. |
| `verification/` | A design claim that can be simulated gets a scenario; the five invariants are asserted in every scenario and in the property-based tests. |
| `docs/capacity.md` | Every figure comes from `verification/capacity.py`; the test rejects any other. |
| `docs/*.pdf` | Rebuilt with `make pdf`, committed after every source it renders. |

## Commit messages

```
<type>(<scope>): <what changed, imperative, under 72 characters>

<why: the defect or the need, with evidence>
<what was decided, and what was rejected if it is not obvious>
<how it is checked>
```

Types: `feat`, `fix`, `docs`, `test`, `build`, `ci`, `chore`.

## Before handing to the reviewer

- `make check` passes at the branch tip, and `make check-commits` at every commit.
- The working tree is clean; no generated file differs from its source.
