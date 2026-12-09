# ADR-0005: Consent at send time, least privilege, minimal PII

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

The payload carries a **consent status**, but that is a *snapshot* taken when the CRM published.
Events can wait in the broker for 30 minutes during an outage, or for hours while parked.
Consent law is purpose- and channel-specific:

- **GDPR Art. 7(3):** withdrawing consent must be as easy as giving it.
- **UK PECR reg. 22:** marketing by SMS or email needs prior consent.
- **WhatsApp Business policy:** sending requires an opt-in.
- **US TCPA, as amended by FCC 26-67 (effective 25 Nov 2026):**
  - An opt-out from one category of informational messages may be scoped to that category.
  - Any opt-out from a promotional message revokes **all** marketing.
  - Revocations must be honoured within 10 business days; a cut to 7 is proposed.
  - Telephone solicitation is allowed only between 08:00 and 21:00 local time for the recipient.

## Decision

### Consent

- **Revocation always beats a queued message.** The adapter consumes `crm.consent.changed`
  into a consent cache (Redis, keyed by `tenant:customer:channel:purpose`). Immediately before
  each provider call, it checks the cache *and* the envelope snapshot; the most restrictive wins.
- A revoked or denied consent produces `SUPPRESSED`. This is a terminal result, not a poison
  event, so the customer continues.
- **Quiet hours** apply to `MARKETING` purpose, using the recipient's time zone from the event.
  An event inside quiet hours is *deferred* until the window opens, unless its `expiresAt` falls
  earlier, in which case it becomes `EXPIRED`.
- Our engineering target is to apply a revocation within **seconds**, far inside the legal window.

### Identity and authorisation

- Workloads run on GKE Autopilot with **Workload Identity Federation**: no service-account keys.
- Kafka access uses IAM principals with least-privilege ACLs:
  - `READ` on `crm.contact.requested.v1` and the consumer group;
  - `READ`/`WRITE` on the adapter's own topics;
  - nothing else.
- The provider uses OAuth 2.0 client credentials **per tenant**. Secrets live in Secret Manager
  with rotation, and only short-lived tokens are held in memory.
- **Tenant binding:** the adapter keeps a **tenant registry** mapping each publishing principal
  and CloudEvents `source` to the tenants it may publish for. An event whose `tenantid` is outside
  that set is `REJECTED` with `TENANT_MISMATCH` and raises a security alert, so one tenant can never
  spend another tenant's quota or provider account.
- Operator APIs (replay, skip, release) sit behind IAP with RBAC roles. Bulk actions need
  **four-eyes approval** (ADR-0006).

### Validation at the boundary

Validation happens in layers:

1. **Schema:** JSON Schema draft-07 (the dialect AsyncAPI 3.0 supports natively), versioned in the schema registry, with `BACKWARD_TRANSITIVE`
   compatibility on the input subject.
2. **Semantic:**
   - the template exists for the tenant and channel;
   - the parameters match the template's placeholders;
   - E.164 / RFC 5322 checks on any contact points;
   - a size limit of 64 KB.
3. **Reason codes:** every failure maps to a machine-readable reason code, with no free text that
   could echo PII.

### Sensitive data

- Payloads carry identifiers and template parameters, not message bodies.
- Logs and metrics carry `customerRef = HMAC-SHA256(tenant key, customerId)`, **never** parameter
  values. Log filters enforce redaction.
- Encryption:
  - **CMEK** (Cloud KMS) on Kafka, Cloud SQL and Redis.
  - TLS 1.3 in transit.
  - The DLQ payload is encrypted at field level with a separate key, so operators see the redacted
    summary by default and decrypting is an audited action.
- **Retention:**
  - broker: 7 days;
  - ledger: 8 days;
  - DLQ: 30 days;
  - audit log: 13 months (policy assumption).
- Erasure requests are honoured by crypto-shredding the per-customer key that encrypts DLQ and
  hold-list payloads. Copies in the broker expire with the 7-day retention, and the ledger holds
  only identifiers, so every copy is gone well within GDPR's one-month response time.
- **Nothing queued for an erased customer is sent.** Events for the customer may still be in the
  input topic, the deferred lane or a hold list when the erasure arrives (as an `ERASED` record on
  `crm.consent.changed.v1`). Sending them would contact a person who asked to be forgotten, with
  data that should no longer exist. So, in one transaction:
  - every held event of the customer ends `SUPPRESSED` / `CUSTOMER_ERASED`, and a park is closed
    (its blocking event keeps its terminal result);
  - an **erasure tombstone** is written: the keyed hash of `tenantId:customerId`, with no other
    data, kept for the 8-day dedup horizon, longer than any broker copy can live. Any later event
    for the customer ends `SUPPRESSED` / `CUSTOMER_ERASED` without being decrypted or sent.
  - A call already in flight cannot be recalled; at most one message per customer, sent before
    the erasure was received, is the residual case, and it is recorded in the audit log.

### Audit

- **Cloud Audit Logs** record admin and data access.
- An **append-only application audit log** records every operator or assistant action: who,
  what, which event ids, why, the before and after state, and the approval chain.

## Alternatives considered

| Option | Why not chosen |
|--------|----------------|
| **Trust the consent snapshot in the envelope** | It can be over two hours old after an outage (135 min in the worst case, per the capacity model), or days old after parking; a withdrawal in the meantime would be ignored, contrary to GDPR Art. 7(3). |
| **Call a CRM consent API before every send** | Makes every send depend on CRM availability and adds ~1,800 calls/s of load. The compacted consent stream plus a local cache gives the same freshness without the coupling. |
| **Tokenise contact points in a vault and detokenise at send** | Stronger isolation, but a second hot-path dependency at 1,800 calls/s. Field-level encryption of stored copies is chosen now; a vault remains an upgrade path. |
| **Provider keys in environment variables or config** | Leak through dumps, logs and images, and cannot be rotated without a deploy. Secret Manager with short-lived tokens is used instead. |

## Consequences

- ➕ The adapter cannot send to a customer who withdrew consent, even after a 30-minute outage or
  a day of parking.
- ➖ It adds a dependency on the consent stream, which the CRM owns. If the consent cache is
  stale beyond a threshold, the adapter **fails closed** for `MARKETING` traffic only.
  Transactional messages rely on the contract with the customer rather than marketing consent,
  so they keep flowing on the snapshot plus any revocation already cached.
