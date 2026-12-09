# ADR-0002: Poison events park the customer, not the partition

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

The mandatory scenario: for customer **C123**, **E1** succeeds, **E2** repeatedly fails
validation, and **E3** plus **20,000** events for other customers are waiting.

Two common answers are both wrong here:

- **Retry in place** (or "stop on error"): E2 never succeeds, so C123, and in a plain consumer the
  whole partition, is blocked forever. *Repeatedly fails validation* also shows that redelivery is
  looping on a deterministic failure.
- **Retry topic / broker DLQ** (Uber-style `retry-N` topics, Pub/Sub / SQS / Service Bus DLQs):
  E2 is moved aside and **E3 overtakes it**, breaking per-customer order.

## Decision

Classify every failure, then act on the class:

| Class | Examples | Action |
|-------|----------|--------|
| **Deterministic** (retrying cannot help) | schema invalid, unknown template, missing template parameter, provider `400/422` | **No retry.** Emit `REJECTED`, record in the DLQ, **park the customer**. |
| **Transient** (will heal) | `429`, `5xx`, timeout, provider outage | **Never park.** Back off in place (ADR-0004); the customer waits, others continue. |
| **Policy outcome** (not an error) | consent withdrawn, TTL expired | Terminal `SUPPRESSED` / `EXPIRED`; the customer **continues**. |

**Parking** C123 means:

1. A row in `customer_state` marks `C123` as `PARKED`, with the blocking event id and reason code.
2. E2 is written to the DLQ store, with the **full payload encrypted** and a redacted summary for
   operators. A `REJECTED` result event is emitted, and E2's offset counts as complete.
3. Any later event for C123 (E3 and onwards), whether in memory, in the deferred lane or freshly
   fetched, goes to the **hold list** (`parked_event`, ordered by `sequence`), emits `HELD`, and
   counts as complete.
4. The partition, and the 20,000 other events, never notice. The only per-event cost is one lookup
   in the partition-local set of non-active customers.

**Resolution** (operator API, RBAC + audited, ADR-0006):

- **Fix:** submit corrected E2′: same `id` and `sequence`, `revision + 1`. A new revision is a new
  ledger key and a new provider `Idempotency-Key`, so E2′ is never mistaken for a duplicate. E2′ is
  validated before anything changes; an invalid fix is refused and C123 stays parked.
- **Correction from the CRM:** the CRM republishes E2 with the same `id` and `sequence` and
  `revision + 1`. This is the path that needs no one to type values: when the cause is upstream
  (a CRM release dropped a field), the CRM fixes and republishes, and each parked customer is
  released as its correction arrives. The adapter treats it exactly like an operator fix: it is
  validated first, recorded in the audit log with the CRM's service identity as the actor, and
  released in the same transaction. If the correction is still invalid, it ends `REJECTED` as the
  new blocking revision and C123 stays parked.
- **Skip:** release without E2. E2 keeps its `REJECTED` (or `FAILED`) result, which is already
  terminal, so no second result is emitted; the skip and its justification go to the audit log.
- **Discard held** (an option of skip): for example after consent was revoked, end the held events
  as `SKIPPED` (`OPERATOR_SKIPPED`) instead of releasing them. They were `HELD`, so this is their
  first and only terminal result.

Any of these **releases** C123 in **one database transaction**: C123 moves from `PARKED` to
`DEFERRED` with a count, and the hold list (E2′ first, then by `sequence`) is written as outbox
rows that the CDC relay publishes to the deferred topic. A crash can therefore never leave C123
released but its events unpublished. New C123 events keep queueing behind them until the count reaches zero,
then C123 returns to `ACTIVE`. Consent and TTL are re-checked at send time, because held events
may be hours old.

A correction that arrives **after** C123 has moved on (E2 was skipped and E3 was sent) is never
sent: it would reach the customer out of order. It ends `SKIPPED` with `STALE_SEQUENCE`, so the CRM
still gets exactly one result for it.

**Consistency of customer state.** Workers on the input topic, workers on the deferred topic and
the operator API can all act on C123, possibly in different pods. The `customer_state` row is
therefore the **single serialisation point**:

- every state-dependent action (park, hold, redirect to the deferred lane, release, and the return
  to `ACTIVE` when the deferred count reaches zero) is **one transaction that checks the row's
  current state and version** before it writes;
- the in-memory set of non-active customers is only a cache. A transaction that finds a different
  state than the cache expected refreshes the cache and routes the event again.

So an E4 that arrives just after an operator released C123 cannot be appended to a hold list that
is no longer read: the conditional write sees `DEFERRED`, and E4 follows E2′ and E3 to the
deferred lane instead.

**Bounds** (so the database never becomes an uncontrolled queue):

- At most **1,000 held events per customer**. Beyond that, new events are ended as `REJECTED`
  with `PARKED_OVERFLOW`; the CRM sees this on the result topic and can republish later.
- At most **50,000 held events in total** (about 75 MB), with a page at 50 %. Beyond that, new
  holds are ended the same way, so the database stays bounded whatever the CRM sends.
- Parked for over 24 h → escalation.

## A whole tenant failing the same way: quarantine

Some faults are not about one event but about the tenant: a template withdrawn by the provider, a
sender id revoked, a contract change in the CRM. Then **every** event of the tenant fails the same
way, and parking customer by customer would park thousands of them at 70 events/s, fill the
shared 50,000-event hold budget in minutes, and starve other tenants' parks.

- **Trigger.** When **20 distinct customers** of one tenant are rejected with the **same reason
  code within 60 s**, the tenant is quarantined. Twenty is far above what independent data errors
  produce, and small enough that only twenty customers park before it trips.
- **Effect.** The quarantine is one row in `tenant_state`, written with the same version check as
  `customer_state`. Every later event of the tenant, from the input topic, the deferred lane or a
  worker's buffer, is held in a tenant hold list in arrival order (so per customer, in sequence
  order) with `HELD` / `TENANT_QUARANTINED`, `blockedBy` the event that tripped it.
- **Bound.** The tenant hold list is capped at **10,000** events (a fifth of the global budget,
  about 2.4 minutes at 70 events/s, per the [capacity model](../capacity.md)). Beyond it, events end `REJECTED` / `PARKED_OVERFLOW` and the
  CRM republishes after the fix, so one tenant can never take the whole budget.
- **Lift.** After the cause is fixed, an operator lifts the quarantine through the operator API
  (justification required, audited). The held events are released in order through the outbox to
  the deferred lane, exactly like a customer release. The twenty customers that parked before
  the trip are resolved as one cohort by the usual fix or skip.
- A quarantine pages: it means a tenant is receiving nothing.

## Per-tenant ordering policy

`orderingPolicy` (per tenant, default `STRICT`):

- `STRICT` → park as above.
- `INDEPENDENT` → E2 goes to the DLQ but E3 proceeds. This is for tenants whose events are
  self-contained (assumption A5).

## Alternatives considered

| Option | Why not chosen |
|--------|----------------|
| **Retry E2 in place, or stop on error** | E2 is deterministic: no retry can succeed, so C123 (and, with a plain consumer, the whole partition) waits for ever. This is the "repeatedly fails" loop the scenario describes. |
| **Broker DLQ or delayed retry topics** (Uber-style `retry-N`, Pub/Sub / SQS / Service Bus DLQs) | E2 moves aside and E3 overtakes it, which breaks the per-customer order A5 requires. Delayed retry topics also become an unbounded queue. |
| **Drop E2 automatically and continue** | E3 may depend on E2 (A5), and the customer silently loses a message. A skip is legitimate only as an audited human decision. |
| **Park the partition or the tenant** | Same correctness, far larger blast radius: thousands of healthy customers wait for one bad event. |
| **Hold later events in memory** | Lost on a crash or rebalance, and unbounded. The hold list is durable, capped and survives any pod. |

## Consequences

- ➕ The mandatory scenario resolves with no blocked partition, no lost event, and no reordering.
- ➕ "Repeatedly" stops at once: E2 fails **once**. A broker redelivery of E2 hits the dedup ledger
  (`REJECTED` is terminal) and is dropped without re-validation.
- ➖ C123's later messages wait for a human or for the remediation assistant's approved proposal.
  That is the correct trade-off for ordered, customer-facing messages, and it is bounded and
  alerting.
