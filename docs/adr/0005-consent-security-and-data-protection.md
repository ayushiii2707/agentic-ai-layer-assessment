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
- **Tenant binding:** the event's `tenantId` must match the tenant that the publishing principal
  is authorised for, as recorded in the schema registry subject ACL. This prevents one tenant
  spoofing another.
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
- Erasure requests are honoured by crypto-shredding the DLQ payload key per tenant-customer.

### Audit

- **Cloud Audit Logs** record admin and data access.
- An **append-only application audit log** records every operator or assistant action: who,
  what, which event ids, why, the before and after state, and the approval chain.

## Consequences

- ➕ The adapter cannot send to a customer who withdrew consent, even after a 30-minute outage or
  a day of parking.
- ➖ It adds a dependency on the consent stream, which the CRM owns. If the consent cache is
  stale beyond a threshold, the adapter **fails closed** for `MARKETING` traffic only.
