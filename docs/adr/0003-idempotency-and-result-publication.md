# ADR-0003: Three-layer idempotency and an outbox for results

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

The broker delivers at least once, consumers crash and rebalance, and operators replay. The
customer must still receive each message **once**, and every event must produce **exactly one
terminal delivery result**. Kafka exactly-once semantics cover Kafka-to-Kafka only. They cannot
cover an HTTP side effect.

## Decision

### Layer 1: event-id ledger (dedup)

`delivery_ledger(event_id PK, tenant_id, customer_id, sequence, revision, status, attempts,
provider_message_id, updated_at)` on Cloud SQL for PostgreSQL, partitioned by day. Partitions are
dropped after **8 days**, which is longer than the 7-day retention (A8).

The state machine:

```
RECEIVED → SENDING → ACCEPTED
         ↘ REJECTED | SUPPRESSED | EXPIRED | HELD → (released) → SENDING …
                                            ↘ SKIPPED
```

An event whose ledger status is terminal or `HELD` is dropped on redelivery.

### Layer 2: per-customer sequence guard

`customer_state.last_sequence` is the high-water mark.

- An event with `sequence ≤ last_sequence` and a **new** id is a stale re-emit. It is not sent; it
  ends as `SKIPPED` with reason `STALE_SEQUENCE` and is counted, so the CRM still receives exactly
  one terminal result for it.
- `last_sequence` advances only when an event reaches a terminal status, never on fetch, so a
  re-fetch after a crash is not mistaken for a stale re-emit.
- `sequence > last + 1` is a **gap**. It is counted and alerted, but **does not block**: an
  upstream gap must not stall the customer forever.

### Layer 3: provider idempotency key

Every provider call sends `Idempotency-Key: <tenantId>:<eventId>:<revision>`. The key contains
no PII. A retry after a crash between *sent* and *recorded* returns the provider's original
response, so the message is never sent twice (A3).

### `SENDING` is persisted before the HTTP call

On recovery, a `SENDING` row is retried with the **same** key. Only a deliberate operator re-send
bumps `revision`, which creates a new key.

### Transactional outbox for result events

The ledger update and the `outbox` insert happen in **one** PostgreSQL transaction. The
*managed Kafka Connect Debezium PostgreSQL source connector* (GA on the managed service) relays
outbox rows to `adapter.contact.delivery-result.v1`. The result's CloudEvents `id` is
deterministic, `uuidv5(eventId, status, revision)`, so downstream consumers can dedup too.

## Consequences

- ➕ No duplicate sends, and no lost or duplicate results, under any crash point. The
  verification model kills a worker mid-flight to prove it.
- ➕ The CDC relay means no custom polling publisher to run.
- ➖ The ledger write rate is ~2 writes per event, about 2–3k writes/s at peak. That fits
  comfortably in one Cloud SQL Enterprise Plus HA instance with batched commits. Spanner is the
  scale-out path if the tenant count grows by 10×.
