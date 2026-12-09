# ADR-0001: Kafka with key-level parallel consumption

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

Events must reach the provider in order **per customer**, not globally. Input is at-least-once
at up to 1,000 events/s with 3,000/s bursts. The provider can be slow (p99 ≈ 1 s) or down for
30 minutes, so the input side must also be able to **hold a large, bounded backlog** and
**replay** by time.

With a plain consumer group, one partition is processed sequentially: a slow or failing event
blocks every customer hashed to that partition (head-of-line blocking). Avoiding that by
partition count alone needs P ≥ λ·W = 1,000 × 1 s = 1,000 partitions, which is costly and still
leaves HOL blocking in place.

## Decision

1. **Broker: Apache Kafka**, on *Google Cloud Managed Service for Apache Kafka* (GA; IAM-based
   SASL or mTLS, CMEK, schema-registry API, managed Kafka Connect).
2. **Record key = `tenantId:customerId`**, so all events of one customer land in one partition, in
   publish order. **48 partitions** on the input topic. That is sized for consumer parallelism and
   future growth, not bytes: 1,000 × 1.5 KB = 1.5 MB/s.
   **The partition count is never changed in place.** Adding partitions changes which partition
   a key hashes to, so a customer's next event could be consumed from a new partition before its
   earlier events finish on the old one: a silent order violation. Growth beyond 48 uses a new
   topic, `crm.contact.requested.v2`, with more partitions. The CRM switches publishing to it, and
   the adapter starts consuming it only once its lag on the old topic is zero, so each customer's
   old events finish before any new one starts. A brief pause in delivery is the cost; order is
   kept.
3. **Consume with key-level concurrency.** The adapter wraps the consumer in the Confluent
   Parallel Consumer pattern with `ordering = KEY`. Different customers in the same partition
   are processed concurrently, while each customer has **at most one event in flight**.
4. **Rebalances are kept rare and cheap:** the cooperative-sticky assignor with static group
   membership, so a rolling deploy or a pod restart does not move partitions it does not have to.
   Calls still in flight on a revoked partition may finish; the new owner re-sends them with the
   same `Idempotency-Key` (ADR-0003), so a rebalance can never cause a duplicate message.
5. **Offsets commit at the contiguous completion watermark.** An event counts as complete when it
   is terminal, durably parked, or durably redirected (ADR-0002, ADR-0004), so a poison event never
   "sticks" the committed offset.
6. **A worker that lost its partition cannot act on it (fencing).** A pod paused by garbage
   collection or a network partition may not learn of a revocation for seconds, and may still
   try to send or record. Neither can do harm, because the database decides, not the pod:
   - **Dispatch is a claim.** Before sending, the worker sets `customer_state.in_flight_event` in
     a transaction conditional on the row's version and on no other event being in flight. The
     new owner's claim bumps the version, so a stale worker's claim for the next event fails.
     The claim is written in the same transaction that persists `SENDING` (ADR-0003), so fencing
     adds no database round trip: each send is still two transactions.
   - **Every ledger transition is a compare-and-set** on the expected current status
     (`UPDATE … WHERE status = 'SENDING'`). If the new owner already recorded the outcome, the
     stale worker's write matches no row and is discarded, so it cannot add a second result.
   - What the stale worker *can* still do is finish a call it had already started. The new owner
     re-sends that event with the same key, and the provider returns the original response (A3).

## Alternatives considered

| Option | Why not chosen |
|--------|----------------|
| **Pub/Sub with ordering keys** | Close second. But a redelivery triggers redelivery of *all later messages for that key, even acknowledged ones*. The docs state that unacked messages for one key *can delay delivery for other keys*. Its dead-letter forwarding *may not preserve order*. And there is no consumer-side `pause()`, only flow control. Order on the poison path would have to be enforced by the application anyway. |
| **SQS FIFO / Azure Service Bus sessions** | Per-group FIFO is good. But both **break order on dead-lettering**: AWS states plainly *"don't use a dead-letter queue with a FIFO queue if you don't want to break the exact order"*. Retention and time-based replay are weaker than Kafka's. |
| **Kafka share groups (KIP-932, GA in Kafka 4.2)** | Queue semantics with per-record ack, but **no ordering across batches or redeliveries**. That fails the core requirement. |
| **Plain Kafka consumer, 1,000 partitions** | Removes concurrency limits but keeps partition-level HOL blocking and multiplies broker overhead. |

## Consequences

- ➕ The broker's retention (7 days) is the **only** large buffer. A 30-min outage at 1,000/s is
  ≈ 1.8 M events ≈ 2.7 GB, about 0.3 % of retention capacity. Replay by offset or time is native.
- ➕ Consumer parallelism scales with *distinct keys*, not partitions, and pods are added for CPU
  and in-flight work (ADR-0004 §8); Kafka rebalances partitions across them. Egress does not grow
  with pods: it is capped per tenant by the provider, so it grows with tenants (A1).
- ➖ The key-level consumer keeps per-partition state in memory; it must be rebuilt after a
  rebalance. The durable **customer state table** (ADR-0002) is the source of truth, so a new
  owner reloads parked and deferred customers before resuming the partition.
- ➖ Kafka is more to operate than Pub/Sub; the managed service removes broker operations.
