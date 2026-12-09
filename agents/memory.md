# Memory

Durable facts for anyone, person or agent, picking up this repository: what must stay true,
what has been decided and why, and what is still open. Read it at loop step 1; update it at
step 7.

Stages 1 to 5 were completed before this file existed. Their entries below are reconstructed from
the commit history, which remains the authority; commit messages hold the reasoning.

## Standing constraints

**From the brief:** see [`AGENTS.md`](../AGENTS.md#1-load-goals-before-anything-else).

**From the repository owner:**

- Approval is asked at every stage, before anything is pushed or merged.
- Commits are authored by the owner's identity only, and carry no tool-attribution text.
- Nothing is committed directly to `main`; work happens on feature branches.
- Commits are clean: one decision each, with the reasoning in the message.
- Feature branches are kept after merging. Only stale branches, as defined in the
  [playbook](playbook.md#branch-hygiene), are deleted.

## Invariants

What every design change must preserve, checked in every verification scenario and, in
production, by the checks in [`docs/operability.md`](../docs/operability.md):

| | Invariant |
|-|-----------|
| I1 | The provider receives each customer's events in sequence order |
| I2 | Each `(eventId, revision)` reaches the provider at most once |
| I3 | No tenant ever exceeds the provider's 100 req/s |
| I4 | Every event gets exactly one terminal result, unless it is still `HELD` |
| I5 | While a customer is parked, nothing past its blocking event has been sent |

## Decision log

| Stage | Date | Branch, commits | Decided | Review findings fixed |
|-------|------|-----------------|---------|-----------------------|
| 0. Bootstrap | 2026-12-08 | `main` `5db0273` | One bootstrap commit so feature branches have a base | none |
| 1. Foundation | 2026-12-08 | `chore/repo-foundation`, 9 commits `e50cd14`…`aa31697` | Assumptions A1–A8; ADR-0001 to 0006: Kafka with key-level concurrency, park the customer, three-layer idempotency with an outbox, GCRA + AIMD + breaker + deferred lane, consent at send time, guarded replay with a human-approved assistant | Schema dialect aligned with AsyncAPI (draft-07) |
| 2. Contracts | 2026-12-08 | `feat/event-contracts`, 7 commits `31416b9`…`472edb0`; merged `0c9e86a` | CloudEvents 1.0 envelope; result event with one terminal per event; C123 examples; AsyncAPI 3.0 and operator OpenAPI 3.1; status and reason-code catalogue | none |
| 3. Diagrams | 2026-12-08 | `feat/architecture-diagrams`, 5 commits `239f5b1`…`2cae6d5`; merged `e545b66` | Component view; normal and poison sequences generated from one spec | Route before validate; atomic release through the outbox; assistant triggered by the result event |
| 4. Verification | 2026-12-08 | `feat/verification-model`, 9 commits `2fccd01`…`16103a8`; merged `6e8c18c` | Executable reference model with scenario tests and invariants I1–I4; CI | A breaker-tripping failure burns no attempt; skip and stale re-emits get exactly one terminal result |
| Review 1 | 2026-12-09 | `docs/design-review`, 10 commits `2ba1d69`…`ab773b7`; fast-forward | Customer state as the single serialisation point; registry outages are transient (A9); assistant verifier, safety and evaluation | Release race; redirect atomicity; ledger arithmetic; tenant binding; erasure scope |
| 5. Explanation | 2026-12-09 | `docs/design-explanation`, 14 commits `b5edca4`…`767bafa`; fast-forward | Bounded outbox; computed capacity model; event-history API; operability; security mapping; two-page explanation and PDFs | Alternatives in every ADR; scale on work, not lag; order-checker scope; ADR index policy |
| 6. Working agreement | 2026-12-09 | `chore/agent-harness`, 4 commits `280e0a6`…`8717879`; fast-forward | This file, `AGENTS.md`, role guides and playbook; guardrails enforced by `make check` and CI | none |
| 7. Edge-case review | 2026-12-09 | `docs/edge-case-review`, 12 commits from `8a41667`, ending with this record; fast-forward | Fencing of stale workers; fixed partition count; payload hash for reused ids; no retry past the idempotency window; tenant quarantine; erasure tombstone; runaway customer bounded by the tenant cap | Data inventory missing the payload hash and tombstone |
| 8. Examiner audit | 2026-12-09 | `fix/republish-and-cohorts` (3), `fix/limits-and-consistency` (5); fast-forward | A CRM correction releases a parked customer; cohort resolution with second-person approval; ledger keyed on event id, revision and event day; Redis fallback of 90 / max_pods; drain time of the busiest tenant; explicit triage of backlog, throttling and invalid events (Q6); CRM obligations as A10 | Six confirmed defects, and contradictions in ADR-0001, AIMD wording and A8/A9; the audit's claim about the burst's duration was wrong (the brief says 2 minutes) |
| 9. Extras | 2026-12-09 | `feat/assistant-artifacts` (2), `feat/generated-visuals` (3), `fix/breaker-probe-lease` (1), `test/property-based` (1); fast-forward | The assistant's prompt, tools, example and verifier are executable; state diagrams and model-drawn backlog charts, in the PDF; property-based tests with I5 and compliance checks C1, C2 | The property tests found a liveness bug: a crash while holding a half-open breaker's probe blocked the tenant. ADR-0004 makes the probe a 5 s lease |
| 10. Full audit | 2026-12-09 | `fix/full-audit`, 12 commits from `d5edea2`, ending with this record and the PDFs | No stale branches (all 15 merged and kept); dead `Parked.since` now feeds the park-age metric; settings keys enforced or removed; the whole C123 story in the PDF; generator covers quarantine, cohorts and CRM corrections; mutation tests in the repo; I5 checked in production | 15 findings F1 to F15: an unread field, a confidence mismatch, an incomplete appendix, a branch and merge policy nothing enforced, `.sh` files unscanned, five stale descriptions, an untriggerable quarantine, cohort approval missing from the component view, a state diagram without the quarantine lift |

**Merge method.** Stages 2 to 4 were merged with merge commits. From the first review onwards,
`main` moves only by fast-forward, so each decision is one commit on `main`.

**Commit messages before the guardrails.** `make check-repo` over the whole of `main` reports 37
messages that break today's rules: 30 commits from stages 1 to 4 have a subject but no body, and 7
subjects are longer than 72 characters. Their reasoning is in the ADRs they add. They are left as
they are: `main` is published, and rewriting it would change every later commit and break the
merged branches kept as records. The rules apply to every commit from stage 6 on, and CI checks
them on each pull request.

## Open items

| Item | Why it is open |
|------|----------------|
| Quarantine threshold (20 customers, one reason, 60 s) | A starting value; tune it against production park rates so independent data errors never trip it |
| Partition-count migration (ADR-0001) | Described, not simulated; rehearse it in staging before it is first needed |
| Breaker probe lease (5 s, calls time out at 3 s) | Proven in the model; confirm the provider's real timeout before production, since the lease must outlive it |
| Deferred lane in generated workloads | The property test reaches 92 % of the model but not the deferred lane, which needs hundreds of buffered events per tenant; `HotTenant` and `HotCustomer` cover it by scenario |
| Paused-worker fencing | Modelled only as discarding responses from an older worker generation; the database claim is specified, not simulated |

## Branch log

| Branch | State | Kept because |
|--------|-------|--------------|
| `chore/repo-foundation` | merged | record of stage 1 |
| `feat/event-contracts` | merged | record of stage 2 |
| `feat/architecture-diagrams` | merged | record of stage 3 |
| `feat/verification-model` | merged | record of stage 4 |
| `docs/design-review` | merged | record of review 1 |
| `docs/design-explanation` | merged | record of stage 5 |
| `chore/agent-harness` | merged | record of stage 6 |
| `docs/edge-case-review` | merged | record of stage 7 |
| `fix/republish-and-cohorts` | merged | record of stage 8 |
| `fix/limits-and-consistency` | merged | record of stage 8 |
| `feat/assistant-artifacts` | merged | record of stage 9 |
| `feat/generated-visuals` | merged | record of stage 9 |
| `fix/breaker-probe-lease` | merged | record of stage 9 |
| `test/property-based` | merged | record of stage 9 |
| `chore/record-stages-8-9` | merged | this record and the rebuilt PDFs |
| `fix/full-audit` | merged | record of stage 10 |
