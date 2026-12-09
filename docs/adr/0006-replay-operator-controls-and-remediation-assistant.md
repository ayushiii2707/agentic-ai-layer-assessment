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
| `POST /v1/tenants/{tenantId}/quarantine:lift` | a quarantined tenant (ADR-0002) | justification required; releases held events in order through the deferred lane |
| `GET /v1/tenants/{tenantId}/cohorts` | parked customers grouped by root cause | counts only; field names, never values |
| `POST …/cohorts/{cohortId}:resolve`, then `…/resolutions/{resolutionId}:approve` | every customer in one cohort: `FIX` with one shared patch, `SKIP`, or `WAIT_FOR_UPSTREAM` | membership pinned at request; executes only after a **second person** approves; each customer released in its own transaction, in `sequence` order; per-customer failures stay parked and are counted |
| `GET /v1/tenants/{tenantId}/events/{eventId}` | one event | answers "what happened to event X?": every revision, transition, attempt and the trace id; redacted |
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
- `RESUME` (the default) never re-sends: events already terminal in the ledger are dropped by
  dedup, so replaying a range after an incident only completes what was unfinished.
  `FORCE_RESEND` is the one deliberate exception to per-customer order, because it re-sends an
  old event after newer ones; that is why it needs a second approver.

### Remediation assistant (agentic, bounded)

When a customer is parked, a **remediation assistant** drafts a resolution so the human only has
to approve it. It runs on the platform's existing LLM gateway. The AI application itself is out
of scope and unchanged.

**Inputs** (all read-only):

- the **redacted** DLQ record: the reason code and the parameter *names*, never their values;
- the template registry entry;
- the last 20 results for the same tenant and template;
- recent schema-registry changes.

**Output:** a JSON proposal validated against `RemediationProposal` in
[`operator-api.openapi.yaml`](../../contracts/operator-api.openapi.yaml):

- `diagnosis`: for example, "template `tmpl_appt_reminder_v3` added required `appointmentTime`
  yesterday; CRM still publishes v2 parameters";
- `cohortSize`: for example, 212 customers parked with the same reason in tenant T-042;
- `proposedAction`: one of `SKIP`, `FIX`, `WAIT_FOR_UPSTREAM` or `ESCALATE_TO_CRM_TEAM`;
- for a `FIX`, the **field names** that need values and their source, **never the values
  themselves**: `CRM_REPUBLISH` (the CRM republishes each corrected event as `revision + 1`, which
  releases each customer on arrival; ADR-0002), `TEMPLATE_DEFAULT` (one value for the whole
  cohort, applied by a cohort fix) or `OPERATOR_INPUT` (single customers only);
- `confidence`, `evidence[]`, the deterministic `verification` result, and the model and prompt
  version.

**How it works, step by step:**

| Step | Done by | Detail |
|------|---------|--------|
| 1. Trigger | event | A `REJECTED` or `FAILED` result for a parked customer. Results with the same tenant, reason and fields join one open cohort, so 212 parks cause one run, not 212. |
| 2. Gather | read-only tools | `get_dlq_summary`, `get_template(id, version)`, `list_recent_results(tenant, template)`, `get_schema_changes(since)`. Each is typed, scoped to the one tenant, and returns codes and names only. |
| 3. Reason | LLM gateway | One structured-output call per cohort, constrained to the proposal schema. |
| 4. Verify | deterministic code | The cohort size is recounted in SQL. A `FIX` is checked against the template registry: the named fields must be exactly the missing required ones. A `SKIP` lists the held events that would be released. A proposal that fails is shown as `ESCALATE_TO_CRM_TEAM` with the failure attached, never as one-click. |
| 5. Decide | human | Approve, edit or reject in the console. Below 0.7 confidence the proposal is shown as advice only, with no approve button. |
| 6. Act | operator API | Accepting a proposal files a cohort resolution with the operator's identity and the `proposalId`; a second person approves it. RBAC, four-eyes and audit apply exactly as for a manual action. |

**Authority:** none. The assistant has **no write tools**. A proposal becomes an *approval
request* in the operator console. The operator approves, edits or rejects it, and only the
approval invokes the API above. Both the proposal and the decision are written to the audit
log.

**Its contract is in files, not prose** ([`contracts/assistant/`](../../contracts/assistant/README.md)):
the prompt, the four tool schemas, an example proposal and an evaluation set. The verifier's checks
are executable ([`remediation_verifier.py`](../../verification/remediation_verifier.py)):

| Check | Refuses a proposal that |
|-------|-------------------------|
| V1 | does not match the `RemediationProposal` schema |
| V2 | states a cohort size different from an independent SQL recount |
| V3 | names fields other than exactly the missing required ones, or attaches a fix to another action |
| V4 | asks for a value source the API cannot execute: operator input for more than one customer, or a template default that does not exist |
| V5 | contains anything value-shaped: an e-mail address, a phone number, a long digit run |
| V6 | takes an action not allowed for the reason code (`TENANT_MISMATCH` may only be escalated) |
| V7 | is under 0.7 confidence: shown as advice, with no approve button |

Every proposal and decision is audited with the actor `assistant:<promptVersion>` beside the
human approvers, so its share of each resolution is visible.

**Batching:** it groups parked customers that share a root cause. One approved proposal can
resolve a whole cohort through the cohort endpoints, still in per-customer `sequence` order. A
cohort `FIX` can only apply a value that is the same for every customer; values that differ per
customer come from the CRM's corrections (ADR-0002), never from a person or the model.

**Safety against its inputs.** Everything the model reads comes from CRM or template data, which
an attacker could shape. So the model never sees parameter values or contact points; template
text and tool results are passed as delimited data, never as instructions; it has no network
access beyond the gateway; and its only output is a proposal that deterministic code verifies and
a human approves. A successful prompt injection could at worst produce a wrong proposal, which
the verifier or the human rejects.

**Evaluation.**

- *Before launch:* an offline set of past parks with their known resolutions. It measures action
  accuracy, verifier pass rate and how often a wrong proposal would have been approvable.
- *At launch:* shadow mode, where proposals are recorded but not shown, compared with what
  operators actually did.
- *In production:* acceptance rate, edit rate, time from park to resolution, and proposals that
  failed verification, per model and prompt version. A drop in acceptance or a rise in
  verification failures alerts, and a kill switch reverts to the manual console.
- *Thresholds and cost bound:* in [`contracts/assistant/`](../../contracts/assistant/README.md#acceptance-thresholds):
  85 % action agreement before launch, a kill switch on 20 % daily verification failures or
  acceptance under 50 % for a week, one call per cohort and at most 200 per tenant per day.

**Self-regulating control loops** (no LLM): the GCRA limiter, AIMD concurrency, the circuit
breaker, pause/resume and the deferred-lane redirect adjust the system without humans. The
assistant handles only what needs judgement.

## Alternatives considered

| Option | Why not chosen |
|--------|----------------|
| **An autonomous agent that resolves parked customers itself** | It would write customer-facing messages without accountability, could invent parameter values, and would be one prompt injection away from mass sends. Judgement is useful; authority is not needed. |
| **No assistant: manual triage only** | Correct but slow. A contract change upstream parks hundreds of customers at once, and reading each one is the dominant cost of recovery. |
| **Rule-based remediation only** | Handles known patterns well and is kept: the verifier is rules. It cannot diagnose a new upstream change, which is where the time goes. |
| **Replay by re-publishing to the input topic** | Interleaves with live traffic, bypasses the 20 % replay share, and makes replays indistinguishable in metrics. The deferred lane with `replayid` avoids all three. |
| **Replay straight to the provider** | Bypasses dedup, consent and the limiter: exactly the guard rails replay most needs. |

## Consequences

- ➕ Mean time to resolve a parked customer drops from "someone reads logs" to "someone clicks
  approve". Cohort grouping turns 212 tickets into 1.
- ➕ Replay can never violate ordering, consent or the provider limit, because it shares the main
  pipeline's guard rails.
- ➖ The assistant is advisory. If the gateway is down, parked customers fall back to the manual
  console, with the same API and audit.
