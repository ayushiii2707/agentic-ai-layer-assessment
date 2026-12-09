"""Specs for the state diagrams: event lifecycle, customer and tenant state, assistant loop.

Each mirrors one ADR, so a change to a rule there should change the spec here:
  delivery-states   ADR-0003 (ledger state machine)
  customer-states   ADR-0002 (park, release, quarantine), ADR-0004 (deferred lane), ADR-0005 (erasure)
  assistant-loop    ADR-0006 (remediation assistant)
"""
from __future__ import annotations

from statediag import Edge, State, StateDiagram, to_mermaid, to_svg

DELIVERY = StateDiagram(
    "Delivery states of one (eventId, revision)",
    "ADR-0003 · every transition is a compare-and-set · bold border = terminal, exactly one per event",
    980, 580,
    states=(
        State("RECEIVED", "RECEIVED", 110, 300),
        State("SENDING", "SENDING", 420, 160, note="persisted before the call"),
        State("HELD", "HELD", 420, 395, "park", note="behind customer or tenant"),
        State("DEFERRED", "DEFERRED", 300, 520, "park", note="on the deferred lane"),
        State("ACCEPTED", "ACCEPTED", 830, 90, "ok", terminal=True),
        State("REJECTED", "REJECTED", 830, 170, "bad", note="customer parks", terminal=True),
        State("FAILED", "FAILED", 830, 250, "bad", note="customer parks", terminal=True),
        State("SUPPRESSED", "SUPPRESSED", 830, 330, "end", note="consent · erasure", terminal=True),
        State("EXPIRED", "EXPIRED", 830, 410, "end", terminal=True),
        State("SKIPPED", "SKIPPED", 830, 490, "end", note="stale · operator skip", terminal=True),
    ),
    edges=(
        Edge("RECEIVED", "SENDING", "valid · consent · token", 0.45),
        Edge("SENDING", "SENDING", "429 / 5xx / timeout: back off, same key", dy=-8),
        Edge("SENDING", "ACCEPTED", "2xx", 0.55, "ok"),
        Edge("SENDING", "REJECTED", "400 / 422", 0.55, "bad"),
        Edge("SENDING", "FAILED", "attempts exhausted · OUTCOME_UNKNOWN", 0.42, "bad"),
        Edge("RECEIVED", "REJECTED", "validation fails", 0.3, "bad"),
        Edge("RECEIVED", "SUPPRESSED", "consent denied · erased", 0.72),
        Edge("RECEIVED", "HELD", "parked · quarantined", 0.5, "park"),
        Edge("RECEIVED", "DEFERRED", "redirect: tenant over 400", 0.4, "park"),
        Edge("HELD", "DEFERRED", "released in one transaction", 0.5, "park"),
        Edge("HELD", "SKIPPED", "skip + discardHeld", 0.5),
        Edge("DEFERRED", "RECEIVED", "consumed from the lane", 0.4, "park"),
        Edge("RECEIVED", "EXPIRED", "expiresAt passed while waiting", 0.74),
    ),
)

CUSTOMER = StateDiagram(
    "Customer and tenant state",
    "ADR-0002 / 0004 / 0005 · one row each, written only by version-checked transactions",
    980, 560,
    states=(
        State("ACTIVE", "ACTIVE", 140, 200, "ok"),
        State("PARKED", "PARKED", 500, 130, "bad", note="hold list ≤ 1,000"),
        State("CDEFERRED", "DEFERRED", 500, 300, "park", note="count of lane events"),
        State("ERASED", "ERASED", 840, 200, "end", note="tombstone, 8 days", terminal=True),
        State("TACTIVE", "TENANT ACTIVE", 140, 480, "ok"),
        State("QUARANTINED", "QUARANTINED", 640, 480, "bad", note="tenant hold ≤ 10,000"),
    ),
    edges=(
        Edge("ACTIVE", "PARKED", "deterministic failure", 0.45, "bad"),
        Edge("PARKED", "PARKED", "invalid correction: new blocking revision"),
        Edge("PARKED", "CDEFERRED", "fix · CRM correction · skip", 0.5, "park"),
        Edge("ACTIVE", "CDEFERRED", "tenant over 400 buffered", 0.3, "park", 12),
        Edge("CDEFERRED", "ACTIVE", "count reaches 0", 0.3, "ok", -12),
        Edge("PARKED", "ERASED", "erasure", 0.5),
        Edge("CDEFERRED", "ERASED", "erasure", 0.5),
        Edge("TACTIVE", "QUARANTINED", "20 customers, one reason, 60 s", 0.5, "bad", 14),
        Edge("QUARANTINED", "TACTIVE", "operator lift, audited · held released in order", 0.5, "ok", -14),
        Edge("ACTIVE", "ERASED", "erasure", 0.78),
    ),
    bands=(("customer_state", 74, 360), ("tenant_state", 400, 545)),
)

ASSISTANT = StateDiagram(
    "Remediation assistant: one cohort",
    "ADR-0006 · read-only tools · deterministic verifier · a second person approves · kill switch reverts to the manual console",
    980, 520,
    states=(
        State("TRIGGER", "TRIGGERED", 95, 150, "flow", note="REJECTED / FAILED result"),
        State("GATHER", "GATHERING", 345, 150, "flow", note="≤ 6 read-only tool calls"),
        State("REASON", "REASONING", 595, 150, "flow", note="1 gateway call"),
        State("VERIFY", "VERIFYING", 870, 150, "ops", note="V1–V7, no model"),
        State("DISCARDED", "DISCARDED", 870, 330, "end", note="logged, never shown", terminal=True),
        State("ADVICE", "ADVICE ONLY", 620, 330, "end", note="confidence < 0.7", terminal=True),
        State("PENDING", "PENDING APPROVAL", 380, 330, "park", note="operator files it"),
        State("EXECUTED", "EXECUTED", 95, 330, "ok", note="cohort API, audited", terminal=True),
        State("DECLINED", "DECLINED", 380, 470, "end", note="edited or rejected", terminal=True),
    ),
    edges=(
        Edge("TRIGGER", "GATHER", "cohort opened", 0.5, "flow", -14),
        Edge("GATHER", "REASON", "evidence", 0.5, "flow", -14),
        Edge("REASON", "VERIFY", "proposal JSON", 0.5, "flow", -14),
        Edge("VERIFY", "DISCARDED", "any check fails", 0.5, "bad"),
        Edge("VERIFY", "ADVICE", "passes, unsure", 0.5),
        Edge("VERIFY", "PENDING", "passes", 0.35, "ops"),
        Edge("PENDING", "EXECUTED", "second person approves", 0.5, "ok", -14),
        Edge("PENDING", "DECLINED", "declined", 0.5),
    ),
)

DIAGRAMS = {"delivery-states": DELIVERY, "customer-states": CUSTOMER, "assistant-loop": ASSISTANT}


def render_all() -> dict[str, str]:
    files = {}
    for name, d in DIAGRAMS.items():
        files[f"{name}.mmd"] = to_mermaid(d)
        files[f"{name}.svg"] = to_svg(d)
    return files
