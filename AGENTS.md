# Working agreement

How work in this repository is planned, done, checked and recorded, by a person or by an AI
coding agent. It was written down after the first five stages (foundation, contracts, diagrams,
verification, design explanation), from the method those stages actually used. Their history is
summarised in [`agents/memory.md`](agents/memory.md). Every stage since then follows it from the
start.

## 1. Load goals before anything else

Read these, in this order, at the start of every task:

1. **The brief.** System Design Question 2, the order-preserving event adapter, summarised below.
2. **[`agents/memory.md`](agents/memory.md)** holds standing constraints, invariants, decisions
   already taken and open items. Do not re-decide what is recorded there without a new reason.
3. **[`docs/assumptions.md`](docs/assumptions.md)** and the **[ADR index](docs/adr/README.md)**.

**The brief, in one table:**

| Asks | Answered in |
|------|-------------|
| Q1 flow diagram; Q2 envelope and result event, identifiers, versioning | `diagrams/`, `contracts/` |
| Q3 partitioning and concurrency; Q4 dedup, retry, rate limit, DLQ; Q5 poison messages | ADR-0001 to ADR-0004 |
| Q6 replay controls and observability | ADR-0006, `docs/operability.md` |
| Mandatory scenario: C123, E2 fails validation, E3 and 20,000 others wait | ADR-0002, `diagrams/poison-message.svg`, `verification/` |
| Submission: component diagram, two sequences, sample JSON, at most two pages | `docs/design.md`, `docs/submission.pdf` |

**Constraints from the brief:** do not redesign the CRM, the AI application or the provider; no
deployable code (contracts, pseudocode and data models are fine); state every assumption that
materially changes correctness or capacity. **Judged on:** boundary clarity, contract quality,
distributed-systems correctness, security, operability, and back-pressure that does not turn the
broker or the database into an uncontrolled queue.

## 2. The loop

Every change goes through the same seven steps. The role that owns each step has its own guide.

| Step | Role | Output |
|------|------|--------|
| 1. Load goals | everyone | The goals above, read; the memory checked for prior decisions |
| 2. Plan | [planner](agents/planner.md) | Stages, branch, one planned commit per decision, acceptance checks |
| 3. Route | [router](agents/router.md) | Each task sent to the right role, files and branch prefix |
| 4. Act | [researcher](agents/researcher.md), [builder](agents/builder.md) | Evidence; then changes, one decision per commit |
| 5. Check action | builder | `make check` passes at **every** commit (`make check-commits`) |
| 6. Review result | [reviewer](agents/reviewer.md) | Findings against the checklist; each fixed in its own commit, or recorded as open |
| 7. Wrap up | planner | Memory updated, pull request description written, approval asked before push |

The procedures behind each step are in the [playbook](agents/playbook.md).

## 3. Guardrails

**Enforced by `make check` and CI** (configured in [`agents/settings.json`](agents/settings.json),
run by [`scripts/check_repo.py`](scripts/check_repo.py)):

- the contract, diagram, verification and capacity suites pass, and generated diagrams match
  their spec;
- every relative link in the Markdown resolves;
- no tool-attribution text, in files or in commit messages;
- in a pull request, every commit subject follows the conventional format and every commit beyond
  a typo fix has a body that explains why;
- the branch name has one of the allowed prefixes, and the branch holds no merge commits, so it
  can reach `main` by fast-forward.

**Kept by people:**

- `main` only moves from a reviewed branch; nothing is committed to it directly.
- One decision per commit. If a file carries two decisions, it is staged in two exact versions.
- Numbers come from `verification/capacity.py`, never typed by hand.
- A contract change updates its examples and tests in the same commit.
- Nothing is pushed without the repository owner's approval.
- Nothing is presented as having happened earlier, or differently, than it did.
