# Verification

An executable reference model of the adapter and the scenario tests that check it. It is **not
deployable code**: it is a deterministic, single-process simulation on a virtual clock, small enough to
read in one sitting. Its job is to turn the design's claims into checks that pass or fail.

| File | Contents |
|------|----------|
| [`adapter_model.py`](adapter_model.py) | Broker, partition worker (stages 1–8), ledger and outbox, customer state, GCRA limiter, circuit breaker, provider stub |
| [`test_scenarios.py`](test_scenarios.py) | One test class per claim |
| [`test_properties.py`](test_properties.py) | Property-based tests: Hypothesis generates workloads and faults, and every invariant must hold |
| [`test_mutations.py`](test_mutations.py) | Mutation tests: the property test must fail on each copy of the model with one safety rule removed |
| [`remediation_verifier.py`](remediation_verifier.py), [`test_remediation.py`](test_remediation.py) | The assistant's deterministic verifier (V1 to V7) and the run over its evaluation set |
| [`capacity.py`](capacity.py), [`test_capacity.py`](test_capacity.py) | Every figure in [`../docs/capacity.md`](../docs/capacity.md), computed; the test fails if the document and the code disagree |

Each class in the model maps to a box in [`../diagrams/component.svg`](../diagrams/component.svg)
and to the ADR that decides it. Statuses, reason codes and the limiter settings (90 req/s, burst 10)
match [`../contracts`](../contracts/README.md) and [ADR-0004](../docs/adr/0004-back-pressure-rate-limiting-and-tenant-isolation.md).

## Invariants checked in every scenario

| | Invariant |
|-|-----------|
| I1 | The provider receives each customer's events in sequence order |
| I2 | Each `(eventId, revision)` reaches the provider at most once |
| I3 | No tenant ever exceeds the provider's 100 req/s |
| I4 | No `(eventId, revision)` gets two terminal results, and every event gets one unless it is still `HELD` behind a parked customer: nothing is lost silently |
| I5 | While a customer is parked, nothing with a higher sequence than its blocking event has been sent: no event overtakes a failure |

## Scenarios

| Scenario | What it proves |
|----------|----------------|
| `MandatoryScenario` | E2 is rejected once even when redelivered; C123 is parked; E3 is `HELD` with `blockedBy` E2 and never sent; the 20,000 other events all succeed and no offset is stuck. A fix sends E1 → E2 rev 1 → E3 exactly once, in order; a skip sends E1 → E3; a skip with `discardHeld` ends E3 as `SKIPPED`; an invalid fix changes nothing |
| `Burst` | 3,000/s for 2 minutes: zero `429`s, in-memory buffering stays under its cap while the backlog sits in Kafka, and the backlog drains at the provider's pace |
| `Outage` | Provider down: every breaker opens, no attempt is burned, no event fails, and everything is delivered after recovery |
| `CrashHoldingTheProbe` | The worker carrying a half-open breaker's only probe dies: the probe is a lease, so it lapses and the tenant drains (found by the property tests) |
| `CrashMidFlight` | A worker dies with calls in flight: the redelivered events reuse their `Idempotency-Key`, so the provider sees each one once |
| `RelayStopped` | The result relay stops for 30 s: fetching pauses, unrelayed outbox rows stay under the pause threshold plus the in-memory buffers, the backlog waits in Kafka, and every event is delivered after the relay recovers |
| `CohortFix` | A CRM release drops a field for one tenant: 40 customers park and are fixed as one cohort; the requester cannot approve it, a second person can, and each customer is released in order |
| `HotTenant` | One tenant floods at 2,000/s: it is redirected to the deferred lane and stays under its limit, while other tenants' p99 latency stays under 2 s |
| `HotCustomer` | A CRM loop sends 600 events for one customer at 1,000/s: the flood moves to the deferred lane, arrives in exact sequence, and partition neighbours keep p99 under 2 s |
| `TenantWideFault` | A tenant's template is withdrawn: fewer than 40 of its 300 customers park before the tenant is quarantined; healthy tenants are untouched; after the fix and an audited lift every held event is delivered in order |
| `LostResponses` | Calls are delivered but their responses lost, then an outage outlasts the provider's key window: the events end `FAILED` / `OUTCOME_UNKNOWN` instead of being re-sent; a control run without the cutoff duplicates |
| `PolicyOutcomes` | Revoked consent gives `SUPPRESSED` without parking; an `INDEPENDENT` tenant lets E3 proceed; a provider `422` parks with `PROVIDER_REJECTED`; an expired event is not sent; a stale re-emit ends `SKIPPED` (`STALE_SEQUENCE`); held events are capped (`PARKED_OVERFLOW`); a reused event id is sent once and flagged; an erased customer's held and queued events end `SUPPRESSED` unsent; every status and reason code comes from the [contract catalogue](../contracts/README.md#reason-codes) |

## Generated workloads

The scenarios check situations someone thought of. [`test_properties.py`](test_properties.py)
lets [Hypothesis](https://hypothesis.readthedocs.io) generate them: up to six customers over three
tenants with random sequences; invalid, unknown-template, consent-denied and provider-rejected
events; outages, lost responses, a worker crash, redelivery, consent revocation and erasure at
random times; tenant quarantines and their lift; then an operator fix, skip, cohort fix (which the
requester cannot approve) or CRM correction, sometimes still invalid. I1 to I3 and I5 must hold mid-run, all five at the
end, plus two compliance checks: nothing reaches a revoked consent (C1) and nothing reaches a
customer after erasure (C2). A failure is shrunk to the smallest workload that still fails.

Runs are derandomized, so CI is repeatable: 300 workloads, about 5 s, reaching 92 % of the model's
lines (the rest is the deferred lane, which `HotTenant` and `HotCustomer` exercise).
`HYPOTHESIS_PROFILE=deep` tries 1,000.

**Does it catch bugs?** [`test_mutations.py`](test_mutations.py) removes one safety rule at a time
from a copy of the model and requires the property test to fail: parking disabled at both guards
(caught by I5), no deduplication of terminal events (I4), consent revocation ignored (C1), an
erased customer's buffered events still sent (C2). A control run of the unchanged copy must pass. **It found one:** a worker crash while
holding a half-open breaker's probe blocked the tenant for ever. ADR-0004 now makes the probe a
lease, and `CrashHoldingTheProbe` pins the case.

Scale is reduced where it does not change the behaviour: 12 partitions instead of 48, and a 2-minute
outage instead of 30. Full-scale figures follow from assumption A1 in
[`../docs/assumptions.md`](../docs/assumptions.md) and the limits in
[ADR-0004](../docs/adr/0004-back-pressure-rate-limiting-and-tenant-isolation.md).

## What the model does not cover

Stated so that no claim is implied that is not checked here:

- **Quiet hours** and the **consent cache** feed (consent is modelled as a revocation lookup).
- **AIMD concurrency**, the **10 % retry budget** and the **20 % replay share**: the GCRA limiter
  and the breaker alone keep the limit, which is the stronger claim.
- **Redis or Cloud SQL failure**, and Kafka rebalancing beyond a single worker crash. Fencing of a
  paused worker is modelled only as discarding responses for an older worker generation.
- **Transport and security** (IAM, mTLS, encryption): covered by ADR-0005, not by simulation.
- **Network jitter between the adapter and the provider.** I3 is measured when the provider stub
  receives each call, which in the model is the moment of dispatch. The 10 req/s gap between the
  limiter's 90 + 10 burst and real traffic patterns is what absorbs jitter in production.

The limiter class is called `TokenBucket`: a bucket of 10 tokens refilled at 90 per second admits
exactly the requests that GCRA with rate 90 and burst 10 admits, so the model and ADR-0004 describe
the same limiter.

```bash
make test-verification     # about 40 s
```
