# Order-Preserving Event Adapter

System design submission: **Integration Layer / AI Platform, Question 2**.

A CRM publishes customer-contact events to a broker with at-least-once delivery. An external
messaging provider must receive them **in order per customer**, but it accepts only
**100 req/s per tenant**, returns `429`/`5xx`, and can be down for **30 minutes**. This repository
designs the adapter between the two. The adapter consumes, validates, transforms, throttles,
delivers and publishes a reliable delivery result, **without ever blocking unrelated customers**.

## The design in five lines

1. **Kafka keyed by `tenantId:customerId`**, consumed with **key-level concurrency**: per-customer
   order, with parallelism across customers, not partitions ([ADR-0001](docs/adr/0001-broker-and-consumer-model.md)).
2. **Deterministic failures park the customer, not the partition.** In the mandatory scenario, E2 is
   rejected once, E3 is held behind it in order, and the 20,000 other events flow
   ([ADR-0002](docs/adr/0002-poison-events-park-the-customer.md)).
3. **Three-layer idempotency** (event-id ledger, per-customer sequence, provider `Idempotency-Key`)
   and a **transactional outbox** for results ([ADR-0003](docs/adr/0003-idempotency-and-result-publication.md)).
4. **The provider limit is never exceeded by construction**: per-tenant GCRA limiter, AIMD
   concurrency and a circuit breaker. Back-pressure keeps the backlog in **bounded broker
   retention**, and a deferred lane isolates hot tenants
   ([ADR-0004](docs/adr/0004-back-pressure-rate-limiting-and-tenant-isolation.md)).
5. **Consent is re-checked at send time**: a revocation always beats a queued message
   ([ADR-0005](docs/adr/0005-consent-security-and-data-protection.md)). Replays are guard-railed,
   and a remediation assistant proposes fixes that a human approves
   ([ADR-0006](docs/adr/0006-replay-operator-controls-and-remediation-assistant.md)).

## Submission at a glance

| The brief asks for | Where it is |
|--------------------|-------------|
| Explanation, at most two pages: ordering, scaling, recovery | [`docs/design.md`](docs/design.md), printed as [`docs/design.pdf`](docs/design.pdf) |
| One component diagram | [`diagrams/component.svg`](diagrams/component.svg) |
| Normal-flow and poison-message sequences | [`diagrams/normal-flow.svg`](diagrams/normal-flow.svg), [`diagrams/poison-message.svg`](diagrams/poison-message.svg) |
| Sample input and output JSON | [`contracts/examples/`](contracts/examples) (the C123 story) |
| Envelope, result event, identifiers, versioning | [`contracts/`](contracts/README.md) |
| Partitioning, concurrency, dedup, retries, rate limiting, DLQ, poison, replay | [ADR-0001 to ADR-0006](docs/adr/README.md) |
| Observability | [`docs/operability.md`](docs/operability.md) |
| Assumptions that change correctness or capacity | [`docs/assumptions.md`](docs/assumptions.md), with the arithmetic in [`docs/capacity.md`](docs/capacity.md) |
| Security | [ADR-0005](docs/adr/0005-consent-security-and-data-protection.md) and [`docs/security-compliance.md`](docs/security-compliance.md) |

Everything above, with the diagrams and sample JSON as appendices, is also in one file:
[`docs/submission.pdf`](docs/submission.pdf).

## Repository map

| Path | Contents |
|------|----------|
| [`docs/assumptions.md`](docs/assumptions.md) | Assumptions that change correctness or capacity, each with its detection guard |
| [`docs/design.md`](docs/design.md) | The two-page design explanation |
| [`docs/capacity.md`](docs/capacity.md) | Capacity model; every figure computed and tested |
| [`docs/operability.md`](docs/operability.md) | SLOs, invariant checks, metrics, alerts, diagnosis and runbooks |
| [`docs/security-compliance.md`](docs/security-compliance.md) | Data inventory, threat model and legal duties mapped to controls |
| [`docs/adr/`](docs/adr/README.md) | Architecture Decision Records |
| [`contracts/`](contracts/README.md) | Input envelope and result event schemas, C123 examples, AsyncAPI and operator OpenAPI, and the remediation assistant's prompt, tools and evaluation set |
| [`diagrams/`](diagrams/README.md) | Component view, normal-flow and poison-message sequences, state diagrams, and backlog charts drawn from the model |
| [`verification/`](verification/README.md) | Executable reference model, scenario tests and property-based tests that check the design's claims |
| [`AGENTS.md`](AGENTS.md), [`agents/`](agents/memory.md) | Working agreement: the loop, role guides, playbook, guardrail settings and project memory |
| [`scripts/`](scripts/check_repo.py) | Guardrail checks run by `make check` and CI |

## Beyond the brief

Each of these is checked by `make check`, not just described:

- **The design runs.** `verification/` simulates the adapter on a virtual clock. Scenario tests
  replay the mandatory C123 case, the 3,000/s burst, a provider outage, crashes, hot tenants and
  lost responses, and assert five invariants: per-customer order, no duplicate, the 100 req/s
  limit, one terminal result per event, and nothing overtaking a failure.
- **Generated workloads found a real bug.** Hypothesis generates customers, bad events, outages,
  crashes, revocations, erasures, quarantines and every kind of fix. It found that a pod dying
  while holding the circuit breaker's probe would block a tenant for ever; ADR-0004 now makes the
  probe a lease. Four deliberate bugs planted in the model are each caught.
- **Numbers are computed, not typed.** Every capacity figure comes from `verification/capacity.py`,
  and a test fails if `docs/capacity.md` disagrees.
- **Pictures cannot drift.** Sequence and state diagrams are generated from one spec as SVG and
  Mermaid; the backlog charts are drawn by re-running the model.
- **The AI assistant is a contract, not a promise.** Its prompt, read-only tools, an example
  proposal and 13 evaluation cases are in `contracts/assistant/`; a deterministic verifier
  (V1 to V7) must pass every case.
- **Guardrails run in CI** at every commit: links, attribution text, the two-page limit, commit
  message rules, branch names and fast-forward-only history.

## Running the checks

```bash
make install   # jsonschema, PyYAML, markdown, Hypothesis
make test      # contracts, diagrams (incl. charts) and verification (scenarios, properties) suites
make check     # every guardrail: suites, diagram sync, links, attribution, commit messages; CI runs it
make check-commits  # replay make check at every commit on the branch
make pdf       # rebuild docs/design.pdf and docs/submission.pdf (needs Chrome or Chromium)
```

## Scope

In scope: the adapter service and its immediate dependencies (broker topics, ledger, rate limiter,
consent cache, operator API). Out of scope, per the brief: the CRM, the AI application and the
provider platform, which are treated as given contracts. What this design needs from them is listed as assumptions A2, A3, A6 and
A10.

**No deployable code, as the brief requires.** The design is expressed as contracts (JSON Schema,
AsyncAPI, OpenAPI), data models and pseudocode-level rules in the ADRs. `verification/` is an
*executable specification*: a single-process simulation on a virtual clock, with no network,
broker or database, used as a test oracle for the design's claims. It cannot be deployed and is
not the adapter. `scripts/` and the CI workflow only check this repository.
