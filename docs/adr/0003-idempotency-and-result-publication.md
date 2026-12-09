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

`delivery_ledger(event_id, revision, event_day, tenant_id, customer_id, sequence, status,
attempts, payload_sha256, ambiguous_since, provider_message_id, updated_at)` on Cloud SQL for
PostgreSQL, with **primary key `(event_id, revision, event_day)`**.

- The key includes `revision` because a correction is a new delivery with its own status and
  terminal result (ADR-0002); keying on `event_id` alone would overwrite the original's history.
- The table is partitioned by `event_day`, and PostgreSQL requires the partition column in the
  key. `event_day` is the UTC date of the envelope's own `time`, which never changes between
  redeliveries, so every copy of an event lands in the same partition and the key is still unique
  per `(event_id, revision)`. Partitioning by arrival time instead would let a redelivery after
  midnight create a second row and slip past dedup.
- Partitions are dropped after **8 days**, which is longer than the 7-day retention (A8). Before a
  partition is dropped, its rows that are not yet terminal (`HELD`, `DEFERRED`, `SENDING`) are
  copied into the default partition, so they are never lost.

The state machine:

```
RECEIVED ─┬─ SENDING ──┬─ ACCEPTED
          │     ↺ 429 / 5xx (backoff, same key)
          │            ├─ REJECTED            provider 400/422: park
          │            └─ FAILED              5 attempts while the breaker was closed: park
          ├─ REJECTED                          validation: park
          ├─ SUPPRESSED | EXPIRED              policy: customer continues
          ├─ SKIPPED                           stale re-emit
          ├─ DEFERRED ── (deferred lane) ── RECEIVED …
          └─ HELD ─┬─ (released) ── DEFERRED …
                   └─ SKIPPED                  discarded by an audited skip
```

Terminal: `ACCEPTED`, `REJECTED`, `FAILED`, `SUPPRESSED`, `EXPIRED`, `SKIPPED`. Each is reached
at most once per `(eventId, revision)`.
Every transition is a compare-and-set on the expected current status, so a worker that lost its
partition cannot overwrite an outcome the new owner already recorded (ADR-0001, fencing).

An event whose ledger status is terminal or `HELD` is dropped on redelivery.

**Reuse of an event id is detected, not trusted.** The ledger stores `payload_sha256`, a hash of
the canonical `data` object, with the first copy of each `(eventId, revision)`. A later copy with
the same key is dropped either way, so the customer receives the first content exactly once. But
if its hash differs, the CRM has reused an id for different content (a producer bug, or a retry
that rebuilt the payload). That copy is counted in `adapter_event_id_conflicts_total`, written to
the audit log with both hashes and no content, and alerted: silently delivering only the first
version could hide a real change the CRM meant to send.

### Layer 2: per-customer sequence guard

`customer_state.last_sequence` is the high-water mark.

- An event **not seen before** (a new id, or a new revision of an old one) with
  `sequence ≤ last_sequence` is stale: a re-emit, or a correction that arrives after the customer
  moved on. It is not sent; it ends as `SKIPPED` with reason `STALE_SEQUENCE` and is counted, so
  the CRM still receives exactly one terminal result for it. The one exception is a correction of
  the event a customer is parked on, which releases the customer (ADR-0002).
- `last_sequence` advances only when an event reaches a terminal status, never on fetch, so a
  re-fetch after a crash is not mistaken for a stale re-emit.
- `sequence > last + 1` is a **gap**. It is counted and alerted, but **does not block**: an
  upstream gap must not stall the customer forever.

### Layer 3: provider idempotency key

Every provider call sends `Idempotency-Key: <tenantId>:<eventId>:<revision>`. The key contains
no PII. A retry after a crash between *sent* and *recorded* returns the provider's original
response, so the message is never sent twice (A3).

### An unanswered call is never re-sent after the key may have expired

The key protects a retry only while the provider still remembers it: at least 24 h (A3). A call
that ends without a response (a timeout or a reset connection) may or may not have been
delivered, and an outage can keep its retries waiting for longer than that.

- The ledger records `ambiguous_since` at the first unanswered attempt of each
  `(eventId, revision)`. A definite answer (`429`, `5xx`) does not set it: the provider did not
  process the request.
- An event whose `ambiguous_since` is more than **20 h** old (the window less a 4 h margin for
  clock and queueing error) is not retried. It ends `FAILED` with `OUTCOME_UNKNOWN`, and the
  customer parks.
- The operator checks the provider's delivery report, then either skips the event (it was
  delivered) or re-sends it as a new revision (it was not). A duplicate is never risked without
  a person deciding.

### `SENDING` is persisted before the HTTP call

On recovery, a `SENDING` row is retried with the **same** key. Only a deliberate operator re-send
bumps `revision`, which creates a new key.

### Transactional outbox for result events

The ledger update and the `outbox` insert happen in **one** PostgreSQL transaction. The
*managed Kafka Connect Debezium PostgreSQL source connector* (GA on the managed service) relays
outbox rows to `adapter.contact.delivery-result.v1`. The result's CloudEvents `id` is
deterministic, `uuidv5(eventId, status, revision)`, so downstream consumers can dedup too. The
same relay publishes hold-list releases and deferred-lane redirects (ADR-0002, ADR-0004): each
outbox row names its destination topic.

### The outbox is bounded, even when the relay stops

An outbox whose relay has stopped is a database queue that grows at up to ~3,600 rows/s, and the
PostgreSQL replication slot behind the connector retains write-ahead log until it catches up,
which can fill the disk. Neither is acceptable, so:

- Outbox rows are pruned only after the connector's committed position has passed them. If the
  slot is ever lost, the connector re-snapshots the outbox table; no result is lost, and the
  deterministic ids let consumers drop the re-published copies.
- **Unrelayed rows are a back-pressure signal.** Above **250,000** unrelayed rows (about 70 s of
  peak output) every worker pauses fetching, exactly as for a full buffer; below 50,000 it resumes.
  Events in memory still finish, so the outbox is bounded by the threshold plus the in-memory
  buffers, and the backlog stays in Kafka.
- `max_slot_wal_keep_size` caps the retained write-ahead log, so a stuck connector can never take
  the database down with it.

## Alternatives considered

| Option | Why not chosen |
|--------|----------------|
| **Kafka exactly-once (transactions)** | Covers consume-transform-produce between Kafka topics only. The side effect here is an HTTP call, which no Kafka transaction can include. |
| **Dedup in Redis with a TTL** | Not in the same transaction as the outcome, and eviction under memory pressure silently re-opens the duplicate window. The ledger is durable and transactional. |
| **Publish results straight to Kafka after the ledger write** | A dual write: a crash between the two loses the result or, on retry, duplicates it. The outbox makes the two one transaction. |
| **A polling outbox publisher** | Custom code, polling load on the database and its own failure modes. The managed CDC connector reads the write-ahead log instead. |
| **Spanner for the ledger** | Unnecessary at ~3,600 transactions/s; it remains the path if the tenant count grows tenfold. |

## Consequences

- ➕ No duplicate sends, and no lost or duplicate results, under any crash point. The
  verification model kills a worker mid-flight to prove it.
- ➕ The CDC relay means no custom polling publisher to run.
- ➖ A stopped relay stops sending as well as results, by design: a message whose result cannot
  be published is held back rather than sent unrecorded. The verification model stops the relay
  to show the outbox stays bounded and nothing is lost.
- ➖ Every delivered event costs two transactions (`SENDING`, then outcome + outbox). Egress is
  capped by the provider at 20 × 90 = 1,800 req/s, so the ledger sees at most ~3,600 transactions/s,
  plus one per hold or redirect. Batching the `SENDING` marks of one poll into a single commit
  halves that. It fits one Cloud SQL Enterprise Plus HA instance; Spanner is the scale-out path
  if the tenant count grows by 10×.
- ➖ A second `HELD` for the same revision (held, released, then held again behind a re-parked
  event) has the same deterministic result id, so downstream dedup drops it. That is intended:
  the consumer already knows the event is held.
