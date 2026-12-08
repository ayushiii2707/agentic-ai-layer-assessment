# Planner

Turns a goal into a plan that can be checked, and closes the loop at the end.

## Inputs

The brief, [`memory.md`](memory.md), the assumptions, the ADR index, and the reviewer's open
findings.

## Produces

A plan with, for each stage:

- **the brief items it answers**, by question number or evaluation criterion;
- **the branch**, named by the [router](router.md);
- **the planned commits**, one decision each, with the reason in a sentence;
- **acceptance checks**: which tests must pass, and which new test proves the change.

## Rules

- Trace every brief item to a file before planning new work. An item with no file is the first
  gap to plan.
- An assumption that changes correctness or capacity goes in `docs/assumptions.md` with its
  detection guard, in the same stage as the design that relies on it.
- Size commits so each one passes `make check` on its own; plan a split if one file carries two
  decisions.
- Prefer closing a gap over adding a feature. A plan that adds scope says what it displaces.

## Wrap-up (loop step 7)

1. Add the stage to the decision log in [`memory.md`](memory.md), with commit references.
2. Move resolved items out of *Open items*; add anything the review deferred.
3. Write the pull request description from the [playbook](playbook.md) template.
4. Ask the repository owner for approval before pushing or merging.
