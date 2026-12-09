# Contracts

| File | What it defines |
|------|-----------------|
| [`schemas/contact-requested.v1.schema.json`](schemas/contact-requested.v1.schema.json) | Input envelope published by the CRM |
| [`schemas/delivery-result.v1.schema.json`](schemas/delivery-result.v1.schema.json) | Result event published by the adapter |
| [`asyncapi.yaml`](asyncapi.yaml) | AsyncAPI 3.0: topics, keys, partitions, retention, security, operations |
| [`operator-api.openapi.yaml`](operator-api.openapi.yaml) | OpenAPI 3.1: parked-customer, cohort, quarantine and replay controls (RBAC, four-eyes) |
| [`examples/`](examples) | The mandatory C123 scenario as real events (E1, poison E2, E3, fixed E2 rev 1) |
| [`assistant/`](assistant/README.md) | The remediation assistant's prompt, read-only tool schemas, example proposal and evaluation set |
| [`tests/`](tests/test_contracts.py) | Contract tests (`make test-contracts`) |

Schemas use **JSON Schema draft-07**, the dialect AsyncAPI 3.0 supports natively, so the same
files drive the schema registry, the AsyncAPI document and the tests.

## Envelope

Both events are **CloudEvents 1.0**. In production they use Kafka *binary* content mode (`ce_*`
headers plus a JSON body); the examples use *structured* mode so they are readable as one document.

| Attribute | Input | Result | Purpose |
|-----------|-------|--------|---------|
| `id` | UUIDv7 set by the CRM | UUIDv5(`eventId:status:revision`) | Dedup key; result ids are deterministic, so a replayed outbox row is recognisable |
| `type` | `com.example.crm.contact.requested.v1` | `com.example.integration.contact.delivery-result.v1` | **Major** version |
| `dataschema` | `…/contact-requested/1.2.0` | `…/delivery-result/1.0.0` | **Minor/patch** version |
| `subject` | customer id | customer id | |
| `tenantid` | ✓ | ✓ | Tenant binding check; rate-limit scope |
| `partitionkey` | `tenantId:customerId` | same | Equals the Kafka record key, so results are ordered per customer too |
| `sequence` | 12-digit, per customer | copied | Order and stale-duplicate detection |
| `causationid` | – | input event id | Links a result to its cause |
| `correlationid`, `traceparent` | ✓ | copied | Correlation across CRM, adapter and provider (W3C Trace Context) |
| `replayid` | only on replays | `data.adapter.replayId` | Separates replays from live traffic in metrics and audit |

`data` carries the brief's payload: **event id** (`id`), **customer id**, **template id**,
**parameters**, **channel**, **consent status**. It also adds the fields that correctness and
compliance need:

- `templateVersion`;
- `purpose`, for consent scope and drain priority;
- `recipient.timeZone`, for quiet hours;
- `expiresAt`, so stale messages are not sent;
- `revision`, which is part of the provider idempotency key.

## Versioning policy

- **Within v1**, schema-registry compatibility is `BACKWARD_TRANSITIVE`. Only optional fields may
  be added, and the adapter can always read every v1 minor version that was ever published.
- **A breaking change** introduces `…requested.v2` on a **new topic**, `crm.contact.requested.v2`.
  The adapter consumes both topics during the migration window, which keeps one customer's events
  on one topic at a time. The CRM cuts over per tenant, so per-customer order is never split
  across topics.
- The adapter rejects a major version it does not know with `SCHEMA_VERSION_UNSUPPORTED`. This
  is deterministic, so the customer is parked rather than retried.

## Status semantics

| Status | Terminal | Customer afterwards | Typical cause |
|--------|----------|---------------------|---------------|
| `ACCEPTED` | ✓ | continues | Provider returned `2xx` (or the original response for a repeated idempotency key) |
| `REJECTED` | ✓ | **parked** (`STRICT`) / continues (`INDEPENDENT`) | Deterministic validation failure, or provider `400`/`422` |
| `HELD` | ✗ | stays parked | Waiting behind the event in `blockedBy`; later gets exactly one terminal result |
| `SUPPRESSED` | ✓ | continues | Consent denied or withdrawn (live cache or snapshot) |
| `EXPIRED` | ✓ | continues | `expiresAt` passed while waiting (outage, quiet hours, parking) |
| `SKIPPED` | ✓ | continues | A held event the operator discarded (`OPERATOR_SKIPPED`), or a stale re-emit (`STALE_SEQUENCE`) |
| `FAILED` | ✓ | **parked** | Transient errors outlasted 5 attempts while the breaker was *closed* (outage time is not counted), or an unanswered attempt is too old to retry safely |

`ACCEPTED` means the provider **accepted the request**, not that the handset received it. Delivery
receipts (delivered, read, undeliverable) arrive later through provider webhooks, which belong to
the provider integration, not to this adapter. They can be added to v1 as new, non-terminal
statuses, a backward-compatible minor version.

Every `(eventId, revision)` produces **exactly one** terminal result. An operator `skip` therefore
emits nothing for the blocking event, which already ended as `REJECTED` or `FAILED`; it is recorded
in the audit log. A `fix`, or a corrected event the CRM republishes (same `id` and `sequence`, `revision + 1`), is a
new revision, so it gets its own terminal result.

## Reason codes

| Code | Category | Retryable | Effect |
|------|----------|-----------|--------|
| `SCHEMA_INVALID` | VALIDATION | no | park |
| `SCHEMA_VERSION_UNSUPPORTED` | VALIDATION | no | park |
| `TENANT_MISMATCH` | VALIDATION | no | park + security alert (publisher not authorised for `tenantid`) |
| `TEMPLATE_UNKNOWN` | VALIDATION | no | park |
| `TEMPLATE_PARAM_MISSING` | VALIDATION | no | park (the C123 E2 case) |
| `CHANNEL_NOT_ALLOWED_FOR_TEMPLATE` | VALIDATION | no | park |
| `RECIPIENT_ADDRESS_INVALID` | VALIDATION | no | park |
| `PROVIDER_REJECTED` | PROVIDER | no | park (`400`/`422`) |
| `RETRIES_EXHAUSTED` | TRANSIENT | no | `FAILED`, park |
| `OUTCOME_UNKNOWN` | PROVIDER | no | `FAILED`, park: an attempt got no response over 20 h ago, so the provider may have forgotten its idempotency key; an operator decides |
| `CUSTOMER_PARKED` | ORDERING | yes | `HELD` behind `blockedBy` |
| `PARKED_OVERFLOW` | ORDERING | yes | `REJECTED`: hold list at its cap (1,000 per customer, 10,000 per quarantined tenant, 50,000 in total); the CRM republishes these events as `revision + 1`, in sequence order, once the customer is released |
| `TENANT_QUARANTINED` | ORDERING | yes | `HELD` behind the event that quarantined the tenant; released in order when an operator lifts the quarantine |
| `CONSENT_NOT_GRANTED` | CONSENT | no | `SUPPRESSED` |
| `CUSTOMER_ERASED` | CONSENT | no | `SUPPRESSED`: the customer was erased (GDPR Art. 17); held and later events are never sent |
| `QUIET_HOURS_EXPIRED` | EXPIRY | no | `EXPIRED`: quiet hours outlasted `expiresAt` |
| `TTL_EXCEEDED` | EXPIRY | no | `EXPIRED` |
| `STALE_SEQUENCE` | ORDERING | no | `SKIPPED`: an event not seen before (new id or new revision) with `sequence` ≤ the customer's last terminal sequence: a re-emit, or a correction that arrived after the customer moved on |
| `OPERATOR_SKIPPED` | OPERATOR | no | `SKIPPED`: held event discarded by an audited `skip` with `discardHeld` |

Reasons carry field **names**, never values. The contract tests assert that no example result
contains a parameter value or contact point.
