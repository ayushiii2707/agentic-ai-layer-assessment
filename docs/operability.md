# Operability: observability, alerts and runbooks

This page answers the observability half of the brief's question 6. Replay controls are in
[ADR-0006](adr/0006-replay-operator-controls-and-remediation-assistant.md). Everything is emitted
with OpenTelemetry and stored in Cloud Monitoring, Cloud Trace and Cloud Logging.

## What "healthy" means

The adapter makes two kinds of promise, so it is measured in two ways.

**Correctness is an invariant, not a percentage.** Any violation pages, whatever its rate:

| Invariant | How it is checked in production |
|-----------|---------------------------------|
| Per-customer order | An *order checker* consumes the result topic and asserts that each customer's `ACCEPTED` sequences only increase, for tenants with the `STRICT` policy. Two cases are out of order by design and excluded: `FORCE_RESEND` replays (their `data.adapter.replayId` resolves to that mode in the audit log), and fixes for `INDEPENDENT` tenants, whose events are declared independent (A5). |
| No duplicate message | Two `ACCEPTED` results with different `providerMessageId` for one `(eventId, revision)`. Idempotent replays by the provider are expected and counted separately. |
| Provider limit respected | The limiter counts its own grants per tenant per second; any second above 100 pages. A `429` is the provider's view of the same limit: a single one can come from the provider counting windows differently, so `429`s page only above 0.1 % of calls for 5 minutes. |
| Nothing unaccounted | A *reconciler* compares event ids on the input topic with the ledger every 5 minutes. An event older than 15 minutes with no ledger row pages. |
| Nothing overtakes a failure | The order checker also holds, per customer, the sequence of any `REJECTED` or `FAILED` result that has not been fixed or skipped; an `ACCEPTED` result with a higher sequence pages. Same exclusions as above. |

These are the same invariants the [verification model](../verification/README.md) checks (I1–I5),
so the tests and production watch for the same failures.

**Timeliness is a service-level objective (SLO)**, over 28 days:

| SLO | Target | Excluded, because the adapter cannot help it |
|-----|--------|----------------------------------------------|
| Transactional events reach a terminal result within 10 s of publication | 99 % | Minutes when the tenant's breaker is open, or the tenant is over its quota (A1) |
| All events reach a terminal result, or `HELD`, within 60 s | 99.5 % | Same |
| Results reach the result topic within 5 s of the ledger commit | 99.9 % | None: the relay is the adapter's own |

Exclusions are counted and shown on the same dashboard, so a provider outage is visible without
burning the adapter's error budget.

## Signals

**Metrics.** `tenant` is the widest label; customers never become labels, so cardinality stays at
tens of series per metric.

| Area | Metrics |
|------|---------|
| Flow | `adapter_events_received_total{topic}`, `adapter_results_total{status,reason}`, `adapter_publish_to_terminal_seconds{purpose}` (histogram) |
| Backlog | `adapter_lag_seconds{topic,partition}`, the age of the oldest unread event, which reads in time rather than counts; `adapter_buffered_events{lane}`, `adapter_consumer_paused{reason}` |
| Provider | `adapter_provider_requests_total{code}`, `adapter_provider_latency_seconds`, `adapter_provider_idempotent_replays_total` |
| Control loops | `adapter_limiter_wait_seconds`, `adapter_inflight`, `adapter_aimd_limit`, `adapter_breaker_state` |
| Poison and isolation | `adapter_parked_customers{reason}`, `adapter_held_events`, `adapter_park_age_seconds`, `adapter_deferred_customers`, `adapter_quarantined_tenants`, `adapter_event_id_conflicts_total`, `adapter_erasure_suppressed_total` |
| Dependencies | `adapter_outbox_unrelayed_rows`, `adapter_consent_cache_age_seconds`, `adapter_registry_lookup_errors_total`, `adapter_sequence_gaps_total` |
| Operator plane | `adapter_replay_events_total{replay_id}`, `assistant_proposals_total{action,verification}`, `assistant_acceptance_ratio` |

**Traces.** The CRM's W3C `traceparent` travels in the envelope, so one trace runs from the CRM's
publish through every adapter stage (consume, dedup, route, validate, consent, throttle wait,
deliver, record) to the provider call. A released or deferred event starts a new trace *linked* to
the original, so the path through a park stays navigable. Sampling is tail-based: every park,
rejection and failure is kept, and 1 % of successes.

**Logs.** Structured JSON with `eventId`, `customerRef` (an HMAC, never the customer id), the stage
and the reason code. Parameter values and contact points are never logged (ADR-0005). Operator and
assistant actions go to the separate append-only audit log.

**"What happened to event X?"** `GET /v1/tenants/{tenantId}/events/{eventId}` on the operator API
returns every revision, transition and attempt, with the trace id that opens the full trace.

## Alerts

SLO alerts use multi-window burn rates, so a fast burn pages within minutes and a slow one opens a
ticket without paging anyone at night:

| Severity | Condition |
|----------|-----------|
| Page | Error budget burning at 14.4× over 1 h **and** over 5 min (2 % of the 28-day budget in an hour) |
| Page | 6× over 6 h **and** over 30 min |
| Ticket | 1× over 3 days **and** over 6 h |

Cause-based alerts, each with a runbook below:

| Alert | Condition | Severity |
|-------|-----------|----------|
| Invariant violated | any order, duplicate, unaccounted or sustained `429` violation | Page |
| Drain will not finish | oldest unread event older than the shortest `expiresAt` in its tenant's backlog | Page |
| Parked spike | more than 50 customers parked with one reason in 10 minutes | Ticket; the assistant opens a cohort proposal |
| Parked too long | any customer parked over 24 hours | Ticket |
| Tenant quarantined | any tenant quarantined (ADR-0002) | Page: the tenant is receiving nothing |
| Hold lists filling | held events above 25,000, half the global cap | Page |
| Result relay lagging | unrelayed outbox rows above 100,000, before the 250,000 pause | Page |
| Event id reused | `adapter_event_id_conflicts_total` above zero: the CRM sent different content under an id already seen | Ticket to the CRM team, with the event ids from the audit log |
| Outcome unknown | any `FAILED` with `OUTCOME_UNKNOWN` | Ticket: check the provider's delivery report, then skip or re-send |
| Consent cache stale | `consent.changed` not consumed for 5 minutes | Page; marketing already fails closed |
| Runaway customer | one customer above 10 events/s for 5 minutes (ADR-0004) | Ticket to the CRM team: likely an event loop |
| Tenant over quota | tenant ingress above 70 % of its quota for 15 minutes (A1) | Ticket to the tenant's owner |

## Backlog, throttling or invalid events?

The brief asks for observability that tells these three apart. Each has one signal that only it
moves, so the first dashboard row answers the question without reading logs:

| | Backlog | Provider throttling | Invalid events |
|-|---------|---------------------|----------------|
| **Defining signal** | `adapter_lag_seconds` rising while limiter grants run at the tenant's full 90 req/s | `adapter_limiter_wait_seconds` and `429` / `5xx` rising, or breaker not `CLOSED`, while grants fall below 90 req/s | `adapter_results_total{status="REJECTED",category="VALIDATION"}` and `adapter_parked_customers{reason}` rising |
| **Lag** | rises | rises | flat: parked customers' events leave the lag as `HELD` |
| **Provider calls** | at the limit, all `2xx` | below the limit; `429` or `5xx` present | normal for everyone else |
| **Scope** | one tenant (over quota) or all (burst) | one tenant or all (outage) | one customer, a cohort, or a quarantined tenant |
| **Ends by itself?** | yes, at the drain time in the capacity model | yes, when the provider recovers | no: needs a correction, a fix or a skip |
| **Where it waits** | Kafka | Kafka | hold lists, bounded |

The cases compose: an outage *causes* a backlog. The grant rate separates them: a backlog alone
sends at the full limit; throttling cannot.

## Diagnosis

| Symptom | Most likely cause | Confirm with | Do |
|---------|-------------------|--------------|----|
| Lag rising for every tenant | Provider outage | `adapter_breaker_state` open for most tenants, `5xx` rate | Nothing to fix in the adapter; watch the drain estimate and `EXPIRED` counts |
| Lag rising for one tenant | Tenant over quota | that tenant's ingress against 90 req/s; `adapter_deferred_customers` | Tell the tenant's owner; the deferred lane already protects other tenants |
| Many parks, one reason | Upstream contract change (for example a new required template field) | parks by reason and `fields`; recent template or schema change | Approve or edit the assistant's cohort proposal; ask the CRM team to republish |
| Results stop, sending stops | Result relay down | `adapter_outbox_unrelayed_rows`, connector status | Restart the connector; fetching resumes below 50,000 rows |
| `429`s appear | Limiter misconfigured, or the provider lowered the quota | `adapter_provider_requests_total{code="429"}` by tenant; `Retry-After` values | Lower that tenant's limiter rate; `not_before` already backs every pod off |
| Throughput halves, no errors | Redis unavailable, so pods fall back to `90 / max_pods` | Redis health, `adapter_limiter_wait_seconds` | Restore Redis; correctness is unaffected |
| Everything pauses for about a minute | Cloud SQL failover | database failover event | Nothing: in-flight `SENDING` rows retry with the same key |

## Runbooks

Each runbook starts from its alert, and every action goes through the operator API, so it is
authorised by role and audited.

1. **Provider outage.** Confirm breakers are open and probing. Do not replay or restart anything:
   the backlog is in Kafka and drains on its own: 37.5 minutes on average after a 30-minute
   outage, up to 105 minutes for a tenant at its 70/s ceiling ([capacity model](capacity.md)). Watch `EXPIRED` by purpose; if transactional messages are
   expiring, raise it with the provider and consider shorter `expiresAt` upstream.
2. **Parked spike.** Open the cohort in the console. If the assistant's proposal passed
   verification, review the diagnosis and approve; a cohort needs a second approver. If the cause
   is upstream, choose *wait for upstream*: the customers stay parked, bounded, until the CRM
   republishes the corrected events as `revision + 1`, which releases each customer as its
   correction arrives.
3. **Hold lists filling.** Find the largest cohorts; resolve them first. If the cause cannot be
   fixed soon, `skip` with `discardHeld` for customers whose held messages are obsolete. Never raise
   the cap without a capacity review: the cap is what keeps the database from becoming a queue.
4. **Result relay lagging.** Check the connector and the replication slot. The adapter pauses on its
   own at 250,000 rows. After recovery, confirm the reconciler reports nothing unaccounted.
5. **Replay after an incident.** Create a `RESUME` replay for the affected range as a dry run, check
   the counts by status, then execute; above 100 events it needs a second approver. Use
   `FORCE_RESEND` only for messages that were accepted but provably not delivered, because it
   re-sends out of order.
6. **Erasure request.** It arrives as an `ERASED` record on the consent stream, and the adapter
   suppresses held and queued events behind a tombstone on its own. Crypto-shred the customer's
   payload key, confirm that DLQ and hold-list entries for the customer are unreadable and that
   `CUSTOMER_ERASED` results appear for anything that was queued, and record the request in the
   audit log (ADR-0005).
7. **Tenant quarantined.** Read the reason code and the tripping event in the audit log; the
   cause is almost always outside the adapter (a withdrawn template, a revoked sender, a CRM
   release). Get it fixed, check one held event against the fix, then lift the quarantine. Resolve
   the customers that parked before the trip as one cohort. If the fix will take longer than the
   tenant hold list lasts (about 2.4 minutes of traffic), tell the CRM team that later events will
   end `PARKED_OVERFLOW` and must be republished.
