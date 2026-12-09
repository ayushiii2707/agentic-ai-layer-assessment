# Capacity model

Every number below is computed by [`verification/capacity.py`](../verification/capacity.py) from
the brief and the [assumptions](assumptions.md). `make test` fails if this page quotes a figure the
code does not produce, so the arithmetic cannot drift from the prose. Where a behaviour can also be
simulated, the [verification model](../verification/README.md) checks it.

**Inputs.** From the brief: 1,000 events/s, bursts of 3,000/s for 2 minutes, 100 req/s per tenant,
outages of up to 30 minutes. From the assumptions: at least 20 tenants (A1), 1.5 KB per event (A4),
provider latency 0.2 s p50 and 1 s p99 (A7), 7-day retention (A8).

## 1. The provider limit is the system's ceiling

| Figure | Value | Derivation |
|--------|-------|------------|
| Most requests in any 1 s window, per tenant | **100 req/s** | GCRA rate 90 + burst 10, so the provider's 100 is never exceeded |
| Aggregate egress | **1,800 req/s** | 20 tenants × 90 req/s |
| Headroom over average input | **1.8 ×** | 1,800 ÷ 1,000 |
| Backlog growth if all traffic were one tenant | **910 events/s** | 1,000 − 90, for ever |

The last row is why assumption A1 exists. With one tenant, no buffer, partition count or pod count
can keep up: the provider accepts 90 req/s and 1,000 arrive. Adding pods never raises egress,
because egress is bounded by the provider per tenant, not by the adapter. Pods are scaled (3 to 12)
for CPU and connection count only.

## 2. Burst: 3,000/s for 2 minutes

| Figure | Value | Derivation |
|--------|-------|------------|
| Backlog at the end of the burst | **144,000 events** | (3,000 − 1,800) × 120 s |
| Time to drain it afterwards | **180 s** | 144,000 ÷ (1,800 − 1,000) spare |
| Ingress during the burst | **4.5 MB/s** | 3,000 × 1.5 KB, against 1.5 MB/s normally |

The backlog waits in Kafka, not in memory: each worker pauses fetching at 2,000 buffered events.
The verification `Burst` scenario publishes 360,000 events at 3,000/s and observes zero `429`s, a
peak lag above 100,000 and a drain at 1,800 req/s.

## 3. Provider outage: 30 minutes

| Figure | Value | Derivation |
|--------|-------|------------|
| Events published during the outage | **1,800,000 events** | 1,000/s × 1,800 s |
| Their size | **2.7 GB** | × 1.5 KB |
| Time to drain after recovery, average tenant | **37.5 min** | 1,800,000 ÷ 800/s spare |
| Wait for the average tenant, outage start to delivery | **67.5 min** | 30 + 37.5 |
| Backlog of a tenant at its 70/s ceiling (A1) | **126,000 events** | 70/s × 1,800 s |
| Its drain | **105 min** | 126,000 ÷ (90 − 70)/s: each tenant drains only through its own limiter |
| Its worst wait, outage start to delivery | **135 min** | 30 + 105: the worst wait in the system |
| 7-day retention ÷ outage window | **336 ×** | 7 days ÷ 30 minutes |

Consequences the design acts on:

- **Nothing is dead-lettered by an outage.** Breakers open, attempts are not consumed, and the
  backlog stays in Kafka (ADR-0004). The verification `Outage` scenario shows no `FAILED` event.
- **A message can be up to 135 minutes late** (67.5 for the average tenant), so `expiresAt` matters. A one-time passcode with a
  10-minute expiry ends as `EXPIRED` rather than arriving uselessly late, and the drain serves
  `TRANSACTIONAL` and `INFORMATIONAL` before `MARKETING`.
- **Recovery is not a thundering herd.** The breaker probes one request at a time, and the limiter
  caps every tenant at 90 req/s however large its backlog.

## 4. Concurrency and partitions

| Figure | Value | Derivation |
|--------|-------|------------|
| Partitions needed without key-level concurrency | **1,000 partitions** | λ·W = 1,000/s × 1 s p99 |
| In flight per tenant at p50 latency | **18 requests** | Little's law: 90/s × 0.2 s |
| In flight per tenant at p99 latency | **90 requests** | 90/s × 1 s, under the AIMD cap of 100 |
| In flight across all tenants at p50 | **360 requests** | 1,800/s × 0.2 s |

Key-level concurrency (ADR-0001) is what lets 48 partitions do the work of 1,000: parallelism
comes from distinct customers, not from partitions.

## 5. Storage and state

| Figure | Value | Derivation |
|--------|-------|------------|
| Normal ingress | **1.5 MB/s** | 1,000 × 1.5 KB |
| Input topic at full retention | **907 GB** | 1,000/s × 7 days × 1.5 KB, one replica |
| With replication | **2.7 TB** | × replication factor 3 |
| Memory buffered per worker | **3 MB** | 2,000 events × 1.5 KB |
| Memory buffered across the fleet | **288 MB** | 48 partitions × 2 lanes × 3 MB |
| Ledger transactions | **3,600 transactions/s** | 1,800 sends/s × 2 (`SENDING`, then outcome + outbox) |
| Ledger rows per day | **86.4 million rows/day** | 1,000/s × 86,400 s |
| Ledger rows in the dedup horizon | **691 million rows** | 8 days at the average rate |
| Hold lists, at their global cap | **75 MB** | 50,000 events × 1.5 KB |
| A quarantined tenant fills its hold list in | **2.4 min** | 10,000 events ÷ 70 events/s, the most one tenant sustains (A1) |
| Relay lag tolerated before fetching pauses | **69.4 s** | 250,000 rows ÷ 3,600 rows/s |

Every buffer in the design has a stated bound: Kafka retention (time), worker memory (2,000 per
worker), hold lists (1,000 per customer, 10,000 per quarantined tenant, 50,000 in total), and the
outbox (250,000 unrelayed rows).
The ledger is partitioned by day, so the 8-day horizon is dropped a day at a time rather than
deleted row by row.

## What would change these numbers

| If | Then |
|----|------|
| Fewer than 20 tenants share the load | Egress falls below 1,800 req/s and drain times grow; below 12 tenants (1,080 req/s) an outage backlog drains very slowly. A1's alert fires first. |
| Events are much larger than 1.5 KB | Storage scales linearly; above 64 KB, payloads go by reference (A4). |
| Provider p99 rises above 1 s | AIMD lowers in-flight requests per tenant; throughput holds while the cap of 100 is not reached. |
| The tenant count grows tenfold | The ledger's 36,000 transactions/s leaves one Cloud SQL instance; Spanner is the scale-out path (ADR-0003). |
