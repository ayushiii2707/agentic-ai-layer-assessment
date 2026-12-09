# Order-Preserving Event Adapter: design explanation

The adapter sits between a CRM that publishes contact events at least once (1,000/s, bursts of
3,000/s) and a messaging provider that accepts 100 req/s per tenant, returns `429`/`5xx` and may be
down for 30 minutes. It owns the path from the input topic to the result topic: consumption,
validation, consent, throttling, delivery and the delivery result. The CRM, the AI application and
the provider are unchanged. Two assumptions carry the capacity claims: traffic spans at least 20
tenants (A1), and the provider honours an `Idempotency-Key` (A3).

## Ordering

**Per customer, not per partition.** Events are keyed `tenantId:customerId` on a 48-partition
Kafka topic, so one customer's events share a partition in publish order. A key-ordered consumer
then runs different customers concurrently while keeping **at most one event in flight per
customer**. One slow customer cannot hold up a partition, and 48 partitions do the work that
partition-only parallelism would need 1,000 for (ADR-0001).

**Poison parks the customer, not the partition.** Every failure is classified once:
deterministic (schema, template, provider `400/422`), transient (`429`, `5xx`, timeout) or policy
(consent, expiry). In the mandatory scenario E2 fails validation, so it is `REJECTED` once,
recorded in an encrypted dead-letter store, and C123 is **parked**. E3 is appended to C123's hold
list in sequence order and reported `HELD`, blocked by E2, without being validated or sent. Both
offsets count as complete, so the partition and the 20,000 other events never notice. A broker
redelivery of E2 hits the ledger, where `REJECTED` is terminal, so "repeatedly fails" stops at the
first failure (ADR-0002).

**Release keeps order through one transaction.** An operator, usually approving the remediation
assistant's proposal, fixes E2 as revision 1 or skips it. In one database transaction C123 moves
from `PARKED` to `DEFERRED`, and E2′ and E3 become outbox rows that the CDC relay publishes to the
deferred topic in sequence order. Any C123 event arriving meanwhile follows them there. The
provider receives E1, E2′, E3: nothing lost, reordered or duplicated. The customer-state row is the
only arbiter of such decisions, so a worker in another pod cannot act on a stale view of C123.

**Three layers stop duplicates** (ADR-0003): an event-id ledger whose 8-day horizon outlives the
7-day retention; a per-customer sequence guard that ends stale re-emits as `SKIPPED`; and an
`Idempotency-Key` of tenant, event and revision, so a crash between the provider call and the
ledger write re-sends with the same key and the provider returns its first answer. Results leave
through a transactional outbox with deterministic ids, so every event gets **exactly one terminal
result**.

## Scaling

**The provider is the ceiling, so the design respects it by construction.** Each tenant has a GCRA
limiter in Redis at 90 req/s with a burst of 10, so no second can exceed 100. A `429` sets a shared
`not_before` that every pod honours. AIMD caps in-flight calls per tenant at 100, which Little's law
gives as 100 req/s × 1 s p99. A per-tenant circuit breaker turns an outage into one probe at a time
(ADR-0004).

**Back-pressure makes Kafka the queue.** At 2,000 buffered events a worker pauses fetching
without leaving its group, and unread events wait in the topic. A burst therefore leaves a backlog
of 144,000 events in Kafka, not in memory or a database, and it drains in 180 s at the aggregate
1,800 req/s. Every buffer is bounded: retention by time, memory per worker, hold lists per customer
(1,000) and in total (50,000), and the outbox (fetching also pauses if the result relay lags).

**Tenants are isolated.** A tenant over its share of a worker's buffer is redirected to a deferred
lane with its own consumer group and the same limiter, so a tenant flooding at 20× its quota leaves
other tenants' latency flat. During drains, transactional messages take tokens before marketing,
but never ahead of the same customer's earlier events.

**Pods scale on work, not lag.** Egress is capped per tenant by the provider, so 3 to 12 pods scale
on CPU and in-flight utilisation. Lag counts only when tokens go unused, because during an outage
extra pods would add rebalances, not throughput. More tenants, not more pods, raise throughput (A1).

## Recovery

| Failure | What happens | Bound |
|---------|--------------|-------|
| Provider down 30 min | Breakers open; attempts are not consumed; 1.8 M events wait in Kafka | Drains in 37.5 min on average, 105 min for a tenant at its 70/s ceiling; nothing is dead-lettered; late messages end `EXPIRED` |
| Pod crash mid-call | Partition reassigned; the `SENDING` row is re-sent with the same key | No duplicate message |
| Paused pod wakes after losing its partition | Its claim and its ledger writes are compare-and-sets that the new owner has already moved past | Cannot send the next event or overwrite a result |
| Call unanswered, then a long outage | Not retried once over 20 h old, inside the provider's 24 h key window | `FAILED` `OUTCOME_UNKNOWN`; an operator decides, no blind duplicate |
| Poison event | Customer parked; later events held | Others unaffected; holds capped |
| Whole tenant fails (template withdrawn) | After 20 customers with one reason in 60 s, the tenant is quarantined, not every customer | 10,000 held for the tenant; others unaffected |
| Redis down | Pods fall back to `90 / max_pods` each | Slower, never over the limit |
| Pod dies holding the breaker's probe | The probe is a 5 s lease, longer than the 3 s call timeout | Lapses; the next pod probes |
| Result relay down | Outbox grows; at 250,000 rows fetching pauses | Bounded; resumes on recovery |
| Consent revoked while queued | Live cache checked before every send | `SUPPRESSED`, never sent |
| Customer erased while queued | Tombstone outlives every broker copy | `SUPPRESSED` `CUSTOMER_ERASED`, never sent |

**Replay is guarded** (ADR-0006): dry run by default, through the deferred lane with the same
dedup, consent and limiter, at most 20 % of a tenant's tokens. `RESUME` never re-sends, while
`FORCE_RESEND` bumps the revision and needs a second approver.

**Operations are judged by invariants and SLOs** ([operability](operability.md)). Order,
nothing-overtakes-a-failure, no-duplicate, limit and nothing-unaccounted checkers page on any
violation. Backlog, throttling
and invalid events each move one signal the others do not: lag at full grant rate, grants below
the limit with `429`/`5xx`, and `REJECTED` validation results with flat lag. Freshness SLOs use
multi-window burn-rate alerts, and a trace follows each event from the CRM to the provider.

**The remediation assistant shortens recovery without holding power.** It triages parks by cohort
using read-only tools that never see parameter values. A deterministic verifier checks every
proposal before a human approves it through the audited operator API.

**Evidence.** A reference model in [`verification/`](../verification/README.md) runs the
mandatory scenario, the burst, an outage, a crash mid-call, a hot tenant and customer, a stopped
relay, lost responses, a tenant-wide fault and an erasure. It asserts per-customer order, no
duplicates, the 100 req/s limit, one terminal result per event and that nothing overtakes a
failure. Property-based tests generate 300 further workloads with faults on every run; they found
the lost-probe case above, and removing any one safety rule from the model makes them fail. Every
figure above is computed in [`capacity.md`](capacity.md), and a test keeps the two in step.
