"""Capacity model: every figure in docs/capacity.md, computed from the brief and the assumptions.

Run `python3 verification/capacity.py` to print the figures. test_capacity.py fails if the
document quotes a figure this module does not produce, so the prose cannot drift from the maths.
"""
from __future__ import annotations

from dataclasses import dataclass

# Given by the brief
INPUT_RPS = 1_000
BURST_RPS = 3_000
BURST_S = 120
PROVIDER_LIMIT_RPS = 100
OUTAGE_S = 30 * 60

# Assumptions (docs/assumptions.md) and decisions (ADRs)
TENANTS = 20                 # A1
CLIENT_RPS = 90              # ADR-0004: GCRA rate
CLIENT_BURST = 10            # ADR-0004: GCRA burst
EVENT_KB = 1.5               # A4, typical
P50_S, P99_S = 0.2, 1.0      # A7
RETENTION_D = 7              # A8
DEDUP_D = 8                  # A8
PARTITIONS = 48              # ADR-0001
BUFFER_CAP = 2_000           # ADR-0004, per worker
LANES = 2                    # input + deferred consumer groups
HOLD_TOTAL = 50_000          # ADR-0002
TENANT_HOLD_CAP = 10_000     # ADR-0002, quarantined tenant
TENANT_MAX_RPS = 70          # A1: sustained ingress of one tenant
REPLICATION = 3              # ADR-0001
TX_PER_SEND = 2              # ADR-0003: SENDING, then outcome + outbox
OUTBOX_PAUSE_ROWS = 250_000  # ADR-0003


@dataclass(frozen=True)
class Figure:
    key: str
    value: float
    unit: str
    derivation: str

    def text(self) -> str:
        v = self.value
        if v >= 100 or float(v).is_integer():
            num = f"{v:,.0f}"
        else:
            num = f"{v:,.1f}"
        return f"{num} {self.unit}".strip()


def figures() -> list[Figure]:
    egress = TENANTS * CLIENT_RPS
    spare = egress - INPUT_RPS
    burst_backlog = (BURST_RPS - egress) * BURST_S
    outage_backlog = INPUT_RPS * OUTAGE_S
    outage_drain_s = outage_backlog / spare
    retention_s = RETENTION_D * 86_400
    retention_gb = INPUT_RPS * retention_s * EVENT_KB / 1e6
    return [
        Figure("limit_window", CLIENT_RPS + CLIENT_BURST, "req/s",
               "GCRA rate + burst: the most any 1 s window can carry, ≤ 100"),
        Figure("egress", egress, "req/s", "tenants × limiter rate = 20 × 90"),
        Figure("headroom", egress / INPUT_RPS, "×", "egress ÷ average input = 1,800 ÷ 1,000"),
        Figure("single_tenant_growth", INPUT_RPS - CLIENT_RPS, "events/s",
               "if all traffic were one tenant: 1,000 − 90, forever (why A1 exists)"),
        Figure("burst_backlog", burst_backlog, "events", "(3,000 − 1,800) × 120 s"),
        Figure("burst_drain", burst_backlog / spare, "s", "burst backlog ÷ (1,800 − 1,000)"),
        Figure("outage_backlog", outage_backlog, "events", "1,000/s × 1,800 s"),
        Figure("outage_gb", outage_backlog * EVENT_KB / 1e6, "GB", "outage backlog × 1.5 KB"),
        Figure("outage_drain_min", outage_drain_s / 60, "min", "outage backlog ÷ 800/s spare"),
        Figure("outage_total_min", (OUTAGE_S + outage_drain_s) / 60, "min",
               "30 min outage + drain: worst wait for an event published as the outage began"),
        Figure("tenant_outage_backlog", TENANT_MAX_RPS * OUTAGE_S, "events",
               "a tenant at its A1 ceiling: 70/s × 1,800 s"),
        Figure("tenant_drain_min", TENANT_MAX_RPS * OUTAGE_S / (CLIENT_RPS - TENANT_MAX_RPS) / 60, "min",
               "its backlog ÷ its own spare, 90 − 70 = 20/s: tenants do not share limiters"),
        Figure("tenant_total_min",
               (OUTAGE_S + TENANT_MAX_RPS * OUTAGE_S / (CLIENT_RPS - TENANT_MAX_RPS)) / 60, "min",
               "30 min outage + that drain: the worst wait in the system"),
        Figure("retention_ratio", retention_s / OUTAGE_S, "×", "7 days ÷ 30 minutes"),
        Figure("retention_gb", retention_gb, "GB", "1,000/s × 7 days × 1.5 KB, one replica"),
        Figure("retention_tb_replicated", retention_gb * REPLICATION / 1e3, "TB", "× replication factor 3"),
        Figure("ingress_mb", INPUT_RPS * EVENT_KB / 1e3, "MB/s", "1,000/s × 1.5 KB"),
        Figure("burst_mb", BURST_RPS * EVENT_KB / 1e3, "MB/s", "3,000/s × 1.5 KB"),
        Figure("partitions_without_key_concurrency", INPUT_RPS * P99_S, "partitions",
               "λ·W = 1,000/s × 1 s p99, needed if each partition processed one event at a time"),
        Figure("inflight_tenant_p50", CLIENT_RPS * P50_S, "requests", "Little's law: 90/s × 0.2 s"),
        Figure("inflight_tenant_p99", CLIENT_RPS * P99_S, "requests",
               "90/s × 1 s: under the AIMD cap of 100"),
        Figure("inflight_total_p50", egress * P50_S, "requests", "1,800/s × 0.2 s"),
        Figure("memory_worker_mb", BUFFER_CAP * EVENT_KB / 1e3, "MB", "2,000 buffered × 1.5 KB"),
        Figure("memory_fleet_mb", PARTITIONS * LANES * BUFFER_CAP * EVENT_KB / 1e3, "MB",
               "48 partitions × 2 lanes × 3 MB: the whole fleet's buffering"),
        Figure("ledger_tx", egress * TX_PER_SEND, "transactions/s", "1,800 sends/s × 2"),
        Figure("ledger_rows_day", INPUT_RPS * 86_400 / 1e6, "million rows/day", "1,000/s × 86,400 s"),
        Figure("ledger_rows_horizon", INPUT_RPS * 86_400 * DEDUP_D / 1e6, "million rows",
               "8-day dedup horizon at the average rate"),
        Figure("hold_mb", HOLD_TOTAL * EVENT_KB / 1e3, "MB", "50,000 held events × 1.5 KB"),
        Figure("tenant_hold_min", TENANT_HOLD_CAP / TENANT_MAX_RPS / 60, "min",
               "10,000 held events ÷ 70 events/s, the most one tenant sustains"),
        Figure("outbox_pause_s", OUTBOX_PAUSE_ROWS / (egress * TX_PER_SEND), "s",
               "250,000 unrelayed rows ÷ 3,600 rows/s: relay lag tolerated before pausing"),
    ]


def main() -> None:
    for f in figures():
        print(f"{f.key:36} {f.text():>24}   {f.derivation}")


if __name__ == "__main__":
    main()
