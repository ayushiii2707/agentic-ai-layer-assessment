# Architecture Decision Records

Each record captures one decision that materially affects correctness, capacity or operability:
the context, the choice, the alternatives rejected and the consequences.

| ADR | Decision | Brief question answered |
|-----|----------|-------------------------|
| [0001](0001-broker-and-consumer-model.md) | Kafka, keyed by `tenantId:customerId`, consumed with key-level concurrency | Q3 partitioning & concurrency |
| [0002](0002-poison-events-park-the-customer.md) | Deterministic failures park the *customer*; later events are held in order | Q5 poison message, mandatory scenario |
| [0003](0003-idempotency-and-result-publication.md) | Event-id ledger + sequence guard + provider idempotency key; results via outbox | Q4 deduplication, Q2 result event |
| [0004](0004-back-pressure-rate-limiting-and-tenant-isolation.md) | GCRA limiter, AIMD, breaker, pause/resume, deferred lane for hot tenants | Q4 retry, rate limiting; back-pressure criterion |
| [0005](0005-consent-security-and-data-protection.md) | Consent re-checked at send time; workload identity; PII minimisation | Security criterion |
| [0006](0006-replay-operator-controls-and-remediation-assistant.md) | Guard-railed replay API; human-approved remediation assistant | Q6 replay controls |

The other questions are answered outside the records: Q1 (flow diagram) in
[`../../diagrams/`](../../diagrams/README.md), Q2 (envelope and result event) in
[`../../contracts/`](../../contracts/README.md), and the observability half of Q6 in
[`../operability.md`](../operability.md).

New records copy the structure of an existing one: **Status · Context · Decision · Alternatives
considered · Consequences**. While the design is under review, records are refined in place and the
reasoning for each change is in its commit message. Once the design ships, a changed decision gets
a new record and the old one is marked `Superseded by ADR-NNNN`.
