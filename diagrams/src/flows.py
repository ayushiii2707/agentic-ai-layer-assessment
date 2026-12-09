"""Specs for the two required sequence diagrams. Run `python3 diagrams/src/flows.py` to regenerate
diagrams/normal-flow.{mmd,svg} and diagrams/poison-message.{mmd,svg}, and the state diagrams
specified in states.py; `--check` fails if any generated file differs from its spec."""
from __future__ import annotations

import sys
from pathlib import Path

import states
from seqdiag import Diagram, Group, Msg, Note, Participant, to_mermaid, to_svg

OUT = Path(__file__).resolve().parents[1]

# ----------------------------------------------------------------------- normal flow

NORMAL = Diagram(
    title="Normal flow · E1 for customer C123",
    subtitle="consume → dedup + customer state → validate/transform → consent → throttle → deliver → record → publish result",
    participants=[
        Participant("CRM", "CRM", "publisher"),
        Participant("K", "Kafka", "crm.contact.requested.v1"),
        Participant("W", "Adapter worker", "partition 17 · lane C123"),
        Participant("DB", "Cloud SQL", "ledger · state · outbox"),
        Participant("R", "Memorystore", "GCRA · consent cache"),
        Participant("P", "Provider API", "100 req/s per tenant"),
        Participant("RT", "Result topic", "delivery-result.v1"),
    ],
    steps=[
        Msg("CRM", "K", "publish E1 · key T-042:C123 · sequence 41\nacks=all · idempotent producer"),
        Msg("K", "W", "poll batch (partition 17)"),
        Msg("W", "W", "enqueue on lane C123\nat most 1 event in flight per customer"),
        Msg("W", "DB", "ledger(E1)? customer_state(C123)?"),
        Msg("DB", "W", "unseen · C123 ACTIVE · 41 = last + 1", "reply"),
        Msg("W", "W", "validate schema · template v3 params · tenant binding\ntransform to provider request"),
        Msg("W", "R", "expiresAt ok · consent(C123, SMS, TRANSACTIONAL)\nGCRA take(T-042), atomic Lua"),
        Msg("R", "W", "GRANTED (live cache ≥ snapshot) · token granted", "reply"),
        Msg("W", "DB", "E1 → SENDING · attempt 1 (before the HTTP call)"),
        Msg("W", "P", "POST /messages\nIdempotency-Key T-042:E1:0 · traceparent"),
        Group("alt", (
            ("2xx accepted", (
                Msg("P", "W", "202 Accepted · pm_01JF3Q8ZC2", "reply"),
                Msg("W", "DB", "one transaction: E1 ACCEPTED + outbox row\n+ last_sequence = 41"),
                Msg("DB", "RT", "Debezium CDC → DeliveryResult ACCEPTED\nid = UUIDv5(E1:ACCEPTED:0)", "result"),
                Msg("W", "K", "commit contiguous offset watermark"),
            )),
            ("429 too many requests", (
                Msg("P", "W", "429 · Retry-After 1 s", "fail"),
                Msg("W", "R", "not_before(T-042) = now + 1 s · every pod backs off"),
                Msg("W", "W", "AIMD: in-flight cap × 0.7 · lane C123 waits\nother customers keep flowing"),
            )),
            ("5xx · timeout · provider down", (
                Msg("P", "W", "503 / timeout", "fail"),
                Msg("W", "W", "breaker counts failure · full-jitter backoff\nwhile OPEN: no attempts burned · pause() at 2,000\nbacklog stays in Kafka retention (bounded)"),
            )),
            ("400 · 422 contract error (deterministic)", (
                Msg("P", "W", "422 · request refused by provider", "fail"),
                Msg("W", "DB", "E1 REJECTED (PROVIDER_REJECTED) · C123 PARKED · DLQ · outbox\nas in the poison flow", "park"),
            )),
        )),
        Msg("RT", "CRM", "consume result · reconcile contact history", "result"),
        Note(("W",), "next C123 event is dispatched only after\nE1 reaches a terminal state: per-customer order", "ok"),
    ],
)

# ---------------------------------------------------------------------- poison flow

POISON = Diagram(
    title="Poison message · mandatory scenario for C123",
    subtitle="E1 succeeds · E2 fails validation · E3 and 20,000 events for other customers are waiting",
    participants=[
        Participant("K", "Kafka", "requested.v1 · deferred.v1"),
        Participant("W", "Adapter worker", "partition 17"),
        Participant("DB", "Cloud SQL", "ledger · customer_state"),
        Participant("P", "Provider API", "100 req/s per tenant"),
        Participant("RT", "Result topic", "delivery-result.v1"),
        Participant("AI", "Remediation assistant", "read-only · proposes"),
        Participant("OP", "Operator", "console · Operator API"),
    ],
    steps=[
        Msg("K", "W", "E1 (C123, sequence 41)"),
        Msg("W", "P", "E1 delivered as in the normal flow"),
        Msg("P", "W", "202 → E1 ACCEPTED", "reply"),
        Msg("K", "W", "E2 (C123, sequence 42)"),
        Msg("W", "W", "C123 ACTIVE → validate: TEMPLATE_PARAM_MISSING (appointmentTime)\ndeterministic failure → no retry", "fail"),
        Msg("W", "DB", "one transaction: E2 REJECTED · C123 PARKED (blocking E2)\nDLQ(E2, payload encrypted) · outbox row", "park"),
        Note(("W", "DB"), "default STRICT ordering policy · a tenant configured INDEPENDENT would let E3 proceed"),
        Msg("DB", "RT", "REJECTED E2 · reason + field names only", "result"),
        Msg("W", "W", "E2 counts as complete → offset watermark advances"),
        Msg("K", "W", "E3 (C123, sequence 43)"),
        Msg("W", "W", "C123 parked → hold E3 without validating or sending it\n(also applies to C123 events already queued in the lane)", "park"),
        Msg("W", "DB", "append E3 to parked_event (sequence order) · outbox row", "park"),
        Msg("DB", "RT", "HELD E3 · blockedBy E2", "result"),
        Group("par", (
            ("meanwhile, same and other partitions", (
                Msg("K", "W", "20,000 events for other customers"),
                Msg("W", "P", "sent at ≤ 90 req/s per tenant, unaffected"),
                Note(("W",), "no partition blocked · no offset stuck", "ok"),
            )),
        )),
        Group("opt", (
            ("broker redelivers E2 (at-least-once, rebalance)", (
                Msg("K", "W", "E2 again"),
                Msg("W", "DB", "ledger(E2) = REJECTED (terminal) → drop"),
                Note(("W",), "the 'repeatedly fails validation' loop ends here", "ok"),
            )),
        )),
        Msg("RT", "AI", "REJECTED result (reason code) triggers triage", "ops"),
        Msg("AI", "DB", "read redacted DLQ record + cohort with the same reason", "ops"),
        Msg("DB", "AI", "212 customers in T-042 · field appointmentTime", "reply"),
        Msg("AI", "AI", "diagnose: CRM sends v2 parameters to template v3\npropose FIX · field appointmentTime · value from CRM (never invented)", "ops"),
        Msg("AI", "DB", "verifier (deterministic): recount cohort in SQL · fields = missing required", "ops"),
        Msg("DB", "AI", "PASSED · cohort 212", "reply"),
        Msg("AI", "OP", "proposal: FIX · cohort 212 · confidence 0.86 · verified · no write access", "ops"),
        Msg("OP", "OP", "review · approve (second approver for a cohort)", "ops"),
        Msg("OP", "DB", "Operator API fix(C123): E2 rev 1 validated · one transaction:\nC123 PARKED → DEFERRED (count 2) · outbox release rows · audit", "ops"),
        Msg("DB", "K", "Debezium CDC: [E2 rev 1, E3] → deferred.v1 in sequence order", "park"),
        Group("loop", (
            ("drain the deferred lane, one C123 event in flight", (
                Msg("K", "W", "E2 rev 1, then E3"),
                Msg("W", "P", "consent re-checked · Idempotency-Key T-042:E2:1, then T-042:E3:0"),
                Msg("P", "W", "202 · 202", "reply"),
                Msg("W", "DB", "ACCEPTED E2 rev 1, ACCEPTED E3 · count 0 → C123 ACTIVE"),
            )),
        )),
        Msg("DB", "RT", "ACCEPTED E2 rev 1 · ACCEPTED E3", "result"),
        Note(("W", "RT"), "provider received E1 → E2′ → E3: order preserved, nothing lost, nothing duplicated", "ok"),
    ],
)

DIAGRAMS = {"normal-flow": NORMAL, "poison-message": POISON}


def render_all() -> dict[str, str]:
    files = {}
    for name, d in DIAGRAMS.items():
        files[f"{name}.mmd"] = to_mermaid(d)
        files[f"{name}.svg"] = to_svg(d)
    files.update(states.render_all())          # state diagrams share the same --check
    return files


def main(argv: list[str]) -> int:
    files = render_all()
    if "--check" in argv:
        stale = [n for n, c in files.items() if not (OUT / n).exists() or (OUT / n).read_text() != c]
        if stale:
            print("out of date:", ", ".join(stale), "→ run `python3 diagrams/src/flows.py`")
            return 1
        print("diagrams up to date")
        return 0
    for name, content in files.items():
        (OUT / name).write_text(content)
        print("wrote", name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
