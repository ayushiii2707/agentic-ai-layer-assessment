# Security and compliance

The decisions are in [ADR-0005](adr/0005-consent-security-and-data-protection.md). This page
checks them from three directions: what personal data exists and where, what an attacker could
do, and which legal duty each control serves. Every row points at the decision or contract that
implements it, so a gap would show as an empty cell. It is an engineering mapping, not legal
advice; retention periods marked *policy* are assumptions for the organisation to confirm.

## Personal data inventory

| Data | Where it exists | Protection | Kept for |
|------|-----------------|------------|----------|
| Contact point (`recipient.address`) | Input topic; DLQ and hold-list payloads; provider request | CMEK at rest, TLS 1.3 in transit; DLQ and hold-list payloads also field-encrypted with a per-customer key | 7 days on the topic; DLQ 30 days (*policy*); held events until released |
| Template parameters (names, appointment times) | Same as above | Same | Same |
| Customer id | Topics, ledger, customer state | CMEK; replaced by `customerRef` (HMAC) in logs, metrics and traces | Ledger 8 days; customer state while non-active |
| Consent state | Consent topic (compacted), Redis cache | CMEK; read-only to the adapter | Latest value per customer, channel and purpose |
| Payload hash (`payload_sha256`) | Ledger | A one-way hash of the event content, kept only to detect a reused event id; never logged or published | Ledger 8 days |
| Erasure tombstone | Ledger database | Keyed hash (HMAC) of `tenantId:customerId`, nothing else; it exists only so that queued copies are never sent | 8 days, longer than any broker copy |
| Operator actions | Append-only audit log | Write-once; access logged | 13 months (*policy*) |
| Reason codes and field names | Result topic, DLQ summary, assistant inputs | No values by construction (contract tests assert it) | 30 days on the result topic |

The remediation assistant appears nowhere in the first two rows: it never receives contact points
or parameter values.

## Threat model

| Threat | Example | Control | Where |
|--------|---------|---------|-------|
| **Spoofing** a tenant | A publisher sends events under another tenant's id to use its quota or provider account | Tenant registry binds principals and `source` to tenants; a mismatch is `REJECTED` (`TENANT_MISMATCH`) with a security alert | ADR-0005; reason catalogue |
| **Spoofing** a workload | A stolen key used to read topics | No service-account keys: Workload Identity Federation; Kafka IAM principals with least-privilege ACLs | ADR-0005 |
| **Tampering** with an event in flight | Changing a recipient between CRM and adapter | TLS on every hop; schema validation; only the CRM principal may write the input topic | ADR-0005, AsyncAPI security |
| **Repudiation** of an operator action | "I never skipped that customer" | Every skip, fix, replay and approval is in the append-only audit log with identity, justification and before/after state | ADR-0006, operator API |
| **Information disclosure** through logs | A phone number in an error message | Reason codes carry field names only; logs use `customerRef`; redaction filters; DLQ decryption is a separate, audited permission | ADR-0005; contract test for leaks |
| **Information disclosure** through the assistant | A prompt-injected template exfiltrates data | The model never sees values; read-only tools scoped to one tenant; no network beyond the LLM gateway | ADR-0006 |
| **Denial of service** by one tenant | A tenant floods 20× its quota | Per-tenant limiter, breaker and deferred lane; other tenants' latency is unaffected | ADR-0004; `HotTenant` scenario |
| **Denial of service** by a poison event | One invalid event blocks a partition | Park the customer, not the partition; hold lists capped | ADR-0002; `MandatoryScenario` |
| **Elevation of privilege** through automation | The assistant resolves customers on its own | The assistant has no write tools; approval calls the API under the human's identity and role; cohorts need four-eyes | ADR-0006 |
| **Elevation of privilege** through replay | Re-sending already-delivered messages at scale | `RESUME` never re-sends; `FORCE_RESEND` needs a second approver; replay limited to 20 % of tokens | ADR-0006 |

## Legal duties and the controls that meet them

| Duty | Source | Control | Where |
|------|--------|---------|-------|
| Withdrawal of consent must be as easy as giving it, and effective | GDPR Art. 7(3) | Revocations stream into a cache checked immediately before every send; a revocation beats any queued or held message | ADR-0005; `PolicyOutcomes` scenario |
| Marketing by SMS or email needs prior consent | UK PECR reg. 22 | Consent is checked per channel **and** purpose; a missing purpose is invalid rather than assumed transactional | ADR-0005; assumption A6 |
| Business-initiated WhatsApp messages need an opt-in | WhatsApp Business messaging policy | `WHATSAPP` sends require consent for that channel | ADR-0005 |
| Opt-outs honoured promptly and in full scope: a promotional opt-out revokes all marketing; an informational opt-out may be scoped to its category | US TCPA as amended by FCC 26-67 (effective 25 Nov 2026) | Consent keyed by channel and purpose; a marketing revocation covers every marketing message; applied in seconds, against a legal window of 10 business days | ADR-0005 |
| No telephone solicitation outside 08:00–21:00 recipient time | TCPA | Quiet hours for `MARKETING`, using `recipient.timeZone`; deferred or `EXPIRED` | ADR-0005 |
| Data minimisation | GDPR Art. 5(1)(c) | Identifiers and template parameters only, no message bodies; tokenised identifiers in telemetry | ADR-0005, input schema |
| Storage limitation | GDPR Art. 5(1)(e) | Every store has a stated retention: 7, 8 and 30 days, or until release | Inventory above |
| Erasure | GDPR Art. 17 | Crypto-shredding the per-customer key; held and queued events end `SUPPRESSED` / `CUSTOMER_ERASED` behind a tombstone that outlives every broker copy; the ledger holds identifiers only | ADR-0005; runbook 6 |
| Security of processing | GDPR Art. 32 | Encryption with customer-managed keys, least privilege, audit, tested recovery | ADR-0005, [operability](operability.md) |
| Accountability | GDPR Art. 5(2) | Append-only audit of every operator and assistant action, with model and prompt version | ADR-0006 |

## Residual risks

| Risk | Why it remains | Mitigation |
|------|----------------|------------|
| The consent stream lags and a revocation arrives after a send | The CRM owns the stream | Marketing fails closed when the cache is older than its threshold; the lag is alerted |
| The provider does not honour `Idempotency-Key` | Assumption A3 | `SENDING` rows are reconciled through the provider's status API before any re-send |
| A legitimate but wrong operator decision | Humans approve proposals | Four-eyes for cohorts and replays, dry runs by default, full audit |
