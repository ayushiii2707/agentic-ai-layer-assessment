# ADR-0004: Back-pressure, rate limiting and tenant isolation

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

The provider allows **100 req/s per tenant**, returns `429` and `5xx`, and may be down for
**30 minutes**. The brief requires that we *"respect the provider limit without turning the broker
or database into an uncontrolled queue"*, and that unrelated customers are never blocked.

## Decision

### 1. Per-tenant rate limiter (GCRA)

- One **GCRA** limiter per tenant, held in Memorystore for Redis Cluster and updated atomically
  with a Lua script. It is shared by all pods.
- It is configured at **90 req/s with a burst of 10**, so no 1-second window can exceed 100.
- If Redis is unavailable, each pod **fails closed** to a local quota of `90 / max_pods` per
  tenant, shared by its input and deferred-lane consumers: 90 ÷ 12 = 7.5 req/s. Dividing by the
  *current* pod count would be unsafe: during a scale-out, pods that have not yet seen the new
  count would each still take the larger share, and together exceed 100. The maximum is fixed in
  configuration, so the sum can never pass 90 however many pods run. Throughput drops while Redis
  is down; the limit holds.
- A `429` sets the tenant's `not_before = now + Retry-After` in Redis, so **every** pod backs off,
  not just the one that was throttled.

### 2. Adaptive concurrency (AIMD) per tenant

- In-flight requests per tenant are capped by Little's law: 100 req/s × 1 s p99 = **100**.
- The cap rises by 1 on each success and is multiplied by 0.7 on a `429` or when latency
  exceeds 2× its baseline.
- This keeps a slow provider from filling the connection pools.

### 3. Circuit breaker per tenant

- **Opens** on 5 consecutive failures, or on ≥ 50 % `5xx`/timeouts over at least 20 calls in 30 s.
- While open, it sends **one probe** after 2 s. The wait doubles after each failed probe, up to
  60 s.
- The probe is a **5 s lease** in the breaker's state, not a flag. Calls time out at 3 s, so a
  live probe is never duplicated; if the pod holding it dies, the lease lapses and the next pod
  probes. As a flag, a crash during the probe would block the tenant until someone restarted it.
- A `429` is **not** a breaker failure; it is rate feedback for the limiter.

### 4. Retries

- **Exponential backoff with full jitter**: `sleep = rand(0, min(30 s, 0.2 s · 2ⁿ))`.
- An event gets up to **5 attempts while the breaker is closed**.
- Time spent while the breaker is open does **not** use up attempts, and neither does the failure
  that opens it, so a 30-minute outage dead-letters nothing. Attempts measure isolated failures of
  one event; an outage is measured by the breaker and bounded by `expiresAt`.
- Each event carries an `expiresAt`. Once past it, the event ends as `EXPIRED` instead of being
  sent late.
- The retry budget is 10 % of a tenant's calls.

### 5. Back-pressure to the broker, so retention is the queue

- Each worker holds at most **2,000** records in memory. At that point it **pauses fetching**,
  using `consumer.pause()` while still calling `poll()`, so the group does not rebalance.
- The same pause is triggered when the result relay falls behind (ADR-0003), so the outbox
  cannot grow without bound either.
- Unread events simply stay in Kafka, where the 7-day retention is 336 times the 30-minute
  outage window ([capacity model](../capacity.md)).
- **No unbounded retry topic and no unbounded database queue exists anywhere in the design.** The
  only events held in the database are hold lists, capped per customer and in total (ADR-0002).

### 6. Tenant isolation: the deferred lane

A partition carries many tenants. If one tenant is over quota or its breaker is open, its queued
events could fill the worker's buffer and stall healthy tenants on the same partition. To prevent
that:

- Past **400 buffered events for one tenant in one worker**, that tenant's *new* events are
  **redirected** to `adapter.contact.deferred.v1`, keyed the same way. A redirect is one
  transaction: the customer is marked `DEFERRED` (count + 1) and an outbox row is written, which
  the CDC relay publishes. The deferred worker decrements the count in the transaction that
  records each outcome, so the count can never drift from what is actually on the lane.
- While a customer's count is above zero, **all** its later events follow it to the deferred lane,
  so order is preserved.
- A separate consumer group drains the deferred lane through the same limiter.
- The deferred topic has the same retention bound, so the backlog moves from one bounded log to
  another bounded log.
- **One hot customer is bounded by the same rule.** A customer can send at most one event at a
  time, about 5 per second at 200 ms latency, so a CRM loop that emits thousands of events for one
  customer queues them all on that one key. Because the customer belongs to a tenant, the 400 cap
  applies: past it, the customer's later events wait on the deferred lane in order instead of in
  memory, and other customers in the partition are unaffected. A per-customer rate above
  10 events per second for 5 minutes raises a ticket, because no real contact pattern looks like
  that.
- During a **global** outage (≥ 50 % of breakers open) redirecting is pointless. Workers simply
  pause, and the backlog stays in the input topic.

### 7. Priority during drain

- The input envelope carries `purpose`. `TRANSACTIONAL` and `INFORMATIONAL` events take limiter
  tokens before `MARKETING` events, using weighted fair queuing within a tenant.
- An expired OTP is worse than a late promotion, so time-sensitive messages go first when
  capacity is scarce.
- Priority chooses **between customers**, never within one: a customer's transactional event never
  overtakes that customer's earlier marketing event.

### 8. Autoscaling follows work, not lag

- Pods (3 to 12 on GKE Autopilot) scale on **CPU and in-flight utilisation** (in-flight requests
  against the AIMD caps), not on consumer lag.
- Lag is the wrong signal here. During a provider outage or a tenant over quota, lag grows because
  the provider is the bottleneck; more pods cannot send any faster, and every scale event triggers
  a rebalance that briefly pauses the partitions it moves.
- Lag in seconds is used only as a secondary signal, when it grows while limiter tokens go unused:
  that is the one case where the adapter itself is the bottleneck.
- Static group membership and the cooperative-sticky assignor (ADR-0001) keep each scale event to
  the partitions that must move.

## Alternatives considered

| Option | Why not chosen |
|--------|----------------|
| **React to `429` only, with no client-side limiter** | Exceeds the provider's limit by design, wastes quota on rejected calls, and providers may penalise persistent offenders. The brief asks for the limit to be respected, not discovered. |
| **A local token bucket per pod** | N pods each at the full rate exceed the limit; splitting the rate statically wastes capacity whenever load is skewed across pods. One shared GCRA key per tenant is exact. |
| **Sliding-window counters** | Several keys or sorted sets per tenant and more Redis work per call; GCRA needs one key and one atomic script, and expresses rate and burst directly. |
| **Fixed concurrency** | Cannot adapt when the provider slows down; AIMD lowers concurrency when latency or `429`s rise. |
| **Delayed retry topics** | Reorder events and form an unbounded queue (ADR-0002). Back-pressure leaves the backlog in the input topic instead. |
| **One topic per tenant** | Strong isolation, but a topic per tenant to create, secure and monitor. The deferred lane gives isolation only to the tenant that needs it, when it needs it. |

## Consequences

- ➕ The provider limit is never exceeded by construction: limiter plus burst ≤ 100 in any 1 s
  window. The verification model asserts the maximum observed rate.
- ➕ A hot or broken tenant cannot starve others. The verification model asserts that healthy
  tenants' latency stays flat while one tenant publishes at 20× its quota.
- ➖ Redis is on the hot path. It is a regional HA cluster, and the fail-closed local quota keeps
  the system correct, if slower, without it.
