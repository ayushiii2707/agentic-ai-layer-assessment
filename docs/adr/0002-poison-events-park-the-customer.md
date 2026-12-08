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

- **Fix-and-replay:** submit corrected E2′ (same `sequence`, `revision + 1`, `supersedes: E2`).
- **Skip:** mark E2 `SKIPPED` with justification.
- **Discard-held:** for example, after consent was revoked, end everything held as `SKIPPED`.

**Release** re-publishes the hold list, sorted by `sequence`, to the deferred topic and sets C123 to
`DEFERRED` with a count. New C123 events keep queueing behind them until the count reaches zero,
then C123 returns to `ACTIVE`. Consent and TTL are re-checked at send time, because held events
may be hours old.

**Bounds** (so the database never becomes an uncontrolled queue):

- At most **1,000 held events per customer**. Beyond that, new events are ended as `REJECTED`
  with `PARKED_OVERFLOW`; the CRM sees this on the result topic and can republish later.
- At most **50,000 held events in total** (about 75 MB), with a page at 50 %.
- Parked for over 24 h → escalation.

## Per-tenant ordering policy

`orderingPolicy` (per tenant, default `STRICT`):

- `STRICT` → park as above.
- `INDEPENDENT` → E2 goes to the DLQ but E3 proceeds. This is for tenants whose events are
  self-contained (assumption A5).

## Consequences

- ➕ The mandatory scenario resolves with no blocked partition, no lost event, and no reordering.
- ➕ "Repeatedly" stops at once: E2 fails **once**. A broker redelivery of E2 hits the dedup ledger
  (`REJECTED` is terminal) and is dropped without re-validation.
- ➖ C123's later messages wait for a human or for the remediation assistant's approved proposal.
  That is the correct trade-off for ordered, customer-facing messages, and it is bounded and
  alerting.
