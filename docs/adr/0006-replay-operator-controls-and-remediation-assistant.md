# ADR-0006: Replay, operator controls and a human-approved remediation assistant

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

Operators need to:

- resolve parked customers;
- re-drive events after an incident;
- answer "what happened to event X?".

Replay is dangerous. It can re-send messages that were already accepted, overtake events that are
newer, or flood the provider during recovery.

## Decision

### Replay API (operator plane)

| Endpoint | Scope | Guard rails |
|----------|-------|-------------|
| `GET /v1/tenants/{tenantId}/parked` | parked customers of a tenant | grouped by reason, with blast radius |
| `POST /v1/tenants/{tenantId}/parked/{customerRef}:skip` | release without the blocking event | justification required; optional `discardHeld` ends held events as `SKIPPED` instead |
| `POST /v1/tenants/{tenantId}/parked/{customerRef}:fix` | supersede the blocking event with a corrected revision, then release | validated before anything changes; an invalid fix returns `422` |
| `POST /v1/replays` | by `eventIds[]`, by `customerRef`, or by `tenantId + [from, to)` time range | **dry run by default**: it returns counts by status and the expected drain time; execution needs a second approver when > 100 events |

There is no separate release call: `skip` and `fix` each release the customer in the same
transaction that resolves it (ADR-0002), so no customer can be left resolved but not released.

All replays share these rules:

- They flow through `adapter.contact.deferred.v1` with the CloudEvents extension
  `replayid=<id>`, so the normal ordering, dedup and consent checks all apply.
- Replay traffic is limited to **20 % of each tenant's tokens**, so it can never starve live
  traffic.
- A **re-send of already accepted events** is never implicit. It requires
  `mode: "FORCE_RESEND"`, which bumps the revision and therefore the provider idempotency key.
  It also requires four-eyes approval and is audited with justification.
- Time-range replays resolve offsets with `offsetsForTimes`, then filter by key. The source
  topic's 7-day retention bounds how far back they can reach.

### Remediation assistant (agentic, bounded)

When a customer is parked, a **remediation assistant** drafts a resolution so the human only has
to approve it. It runs on the platform's existing LLM gateway. The AI application itself is out
of scope and unchanged.

**Inputs** (all read-only):

- the **redacted** DLQ record: the reason code and the parameter *names*, never their values;
- the template registry entry;
- the last 20 results for the same tenant and template;
- recent schema-registry changes.

**Output:** a JSON proposal validated against a schema, with these fields:

- `diagnosis`: for example, "template `tmpl_appt_reminder_v3` added required `appointmentTime`
  yesterday; CRM still publishes v2 parameters";
- `blastRadius`: for example, "212 customers parked with the same reason in tenant T-042";
- `proposedAction`: one of `SKIP`, `FIX` (with a parameter diff), `WAIT_FOR_UPSTREAM` or
  `ESCALATE_TO_CRM_TEAM`;
- `confidence`;
- `evidence[]`.

**Authority:** none. The assistant has **no write tools**. A proposal becomes an *approval
request* in the operator console. The operator approves, edits or rejects it, and only the
approval invokes the API above. Both the proposal and the decision are written to the audit
log.

**Batching:** it groups parked customers that share a root cause. One approved proposal can
resolve a whole cohort, still in per-customer `sequence` order.

**Self-regulating control loops** (no LLM): the GCRA limiter, AIMD concurrency, the circuit
breaker, pause/resume and the deferred-lane redirect adjust the system without humans. The
assistant handles only what needs judgement.

## Consequences

- ➕ Mean time to resolve a parked customer drops from "someone reads logs" to "someone clicks
  approve". Cohort grouping turns 212 tickets into 1.
- ➕ Replay can never violate ordering, consent or the provider limit, because it shares the main
  pipeline's guard rails.
- ➖ The assistant is advisory. If the gateway is down, parked customers fall back to the manual
  console, with the same API and audit.
