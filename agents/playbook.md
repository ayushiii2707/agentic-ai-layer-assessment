# Playbook

The procedures behind the loop in [`AGENTS.md`](../AGENTS.md). Each one is what the repository
actually does; the commands are in the `Makefile`.

## Start a stage

1. Load goals: the brief, [`memory.md`](memory.md), the assumptions and the ADR index.
2. Fetch, and branch from the tip of `main`: `git switch -c <prefix>/<topic> origin/main`, using
   the prefix the [router](router.md) gives.
3. Write the plan (see [planner](planner.md)) before the first edit.

## Commit

- One decision per commit, with the message format in [builder](builder.md).
- **A file that carries two decisions** is committed twice, each time with an exact version
  staged: write the intermediate text, then
  `git update-index --cacheinfo 100644,$(git hash-object -w <file>),<path>`. Never commit a mix
  and explain it away.
- Generated output (sequence diagrams, PDFs) is committed after its source, never before.

## Check

- `make check` at the branch tip: every suite, the diagram sync, links, attribution text, and
  commit messages for the branch.
- `make check-commits` replays `make check` at **every** commit on the branch, so no commit in
  the history is broken, even one that a later commit repairs.
- Render anything visual (SVG, PDF) and look at it before committing it.

## Review

The [reviewer](reviewer.md) reads the whole result against the checklist. Each finding is fixed in
its own commit with the finding in the message body, or recorded under *Open items* in
[`memory.md`](memory.md).

## Pull request

**Title:** the stage in one line. **Description:**

```
What this stage answers in the brief: <questions / criteria>

Changes, by decision:
- <decision>: <why> (<commit>)

Review findings fixed: <list, or none>
Open items: <list, or none>
Checks: make check-commits passes at every commit.
```

## Merge

- Fast-forward only (GitHub "Rebase and merge" gives the same result on a branch that is current
  with `main`). No merge commits for new work, so `main` reads as a list of decisions.
- Only after the repository owner approves.
- Rebuild the PDFs if any rendered source changed: `make pdf`, committed last on the branch.

## Branch hygiene

A branch is **stale** only if *all* of these hold:

- it is **not** merged into `main` (some of its commits are not on `main`);
- no open pull request and no planned work uses it;
- its unmerged work was abandoned or superseded, and that is recorded in [`memory.md`](memory.md).

Merged feature branches are **not** stale: they are kept as the record of each stage. Delete a
stale branch only by its exact name (`git push origin --delete <name>`), never by pattern, and log
the deletion in [`memory.md`](memory.md).

## Wrap up

Update [`memory.md`](memory.md) (decision log, open items, branch log), then ask for approval to
push.
