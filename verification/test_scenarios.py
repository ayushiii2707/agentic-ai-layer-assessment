"""Scenario tests: each proves one claim of the design against the reference model.

Every scenario also checks the global invariants in `assert_invariants`:
  I1 per-customer order: the provider receives each customer's events in sequence order
  I2 no duplicates: each (event, revision) reaches the provider at most once
  I3 rate limit: no tenant ever exceeds the provider's 100 req/s
  I4 one terminal result: no (event, revision) ever gets two terminal results, and every
     published event gets exactly one unless it is still HELD behind a parked customer
"""
from __future__ import annotations

import re
import sys
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from adapter_model import TEMPLATES, TERMINAL, Config, Sim, event  # noqa: E402

CONTRACTS_README = Path(__file__).resolve().parents[1] / "contracts" / "README.md"
APPT = ("tmpl_appt_reminder", 3)
FULL = {"firstName": "Asha", "appointmentTime": "2026-12-09T10:30:00Z", "clinicName": "Leeds"}


def background(n, start_ms, rate_per_s, tenants=20, prefix="B"):
    """n events for n distinct customers, spread over `tenants`, published at `rate_per_s`."""
    step = 1000 / rate_per_s
    return [event(f"{prefix}{i}", f"T-{i % tenants:03d}", f"{prefix}-cust-{i}", 1, start_ms + int(i * step))
            for i in range(n)]


class Base(unittest.TestCase):
    def assert_invariants(self, sim: Sim, published, settled=True):
        sent_ids = Counter((eid, rev) for log in sim.provider.sent.values() for _, eid, rev in log)
        self.assertFalse([k for k, c in sent_ids.items() if c > 1], "I2: duplicate delivery")
        for cust, log in sim.provider.sent.items():
            seqs = [seq for seq, _, _ in log]
            self.assertEqual(seqs, sorted(seqs), f"I1: {cust} out of order")
        self.assertLessEqual(max(sim.provider.max_rate.values(), default=0), sim.cfg.provider_limit_rps, "I3")
        terminal = Counter((r["eventId"], r["revision"]) for r in sim.ledger.outbox if r["terminal"])
        self.assertFalse([k for k, c in terminal.items() if c > 1], "I4: two terminal results")
        held = {(e["id"], e["revision"]) for p in sim.keys.parked.values() for e in p.held}
        held |= {(e["id"], e["revision"]) for q in sim.quarantined.values() for e in q.held}
        missing = [k for e in published if (k := (e["id"], e["revision"])) not in terminal and k not in held]
        if settled:                                          # mid-run, events may still be in flight
            self.assertFalse(missing, "I4: events with no terminal result")
        for cust, parked in sim.keys.parked.items():          # I5: nothing overtakes a blocking event
            later = [seq for seq, _, _ in sim.provider.sent.get(cust, []) if seq > parked.blocking["sequence"]]
            self.assertFalse(later, f"I5: {cust} sent past its blocking event")


class MandatoryScenario(Base):
    """The brief's scenario: E1 succeeds, E2 repeatedly fails validation, E3 and 20,000 others wait."""

    def setUp(self):
        self.sim = Sim()
        self.c123 = [
            event("E1", "T-042", "C123", 41, 0, template=APPT, params=FULL),
            event("E2", "T-042", "C123", 42, 5, template=APPT, params={"firstName": "Asha", "clinicName": "Leeds"}),
            event("E3", "T-042", "C123", 43, 10, template=APPT, params=FULL),
        ]
        redelivered_e2 = dict(self.c123[1], time=2_000)             # at-least-once: E2 arrives again
        self.others = background(20_000, 20, 2_000)
        self.published = self.c123 + self.others
        self.sim.publish(self.c123 + [redelivered_e2] + self.others)
        self.sim.run(120_000)

    def test_e2_rejected_once_and_customer_parked(self):
        s = self.sim
        self.assertEqual(s.ledger.status[("E1", 0)], "ACCEPTED")
        self.assertEqual(s.ledger.status[("E2", 0)], "REJECTED")
        self.assertEqual(s.metrics["validation_failed"], 1, "redelivered E2 is deduplicated, not re-validated")
        self.assertIn("C123", s.keys.parked)
        self.assertEqual(s.dlq[0]["reason"], "TEMPLATE_PARAM_MISSING")
        # adapter_park_age_seconds: the "parked over 24 h" alert (ADR-0002) reads this age
        parked_at = s.keys.parked["C123"].since
        self.assertEqual(s.sample()["oldest_park_age_s"], (s.now - parked_at) / 1000)
        self.assertGreater(s.sample()["oldest_park_age_s"], 0, "C123 has waited since E2 failed")

    def test_e3_held_behind_e2_not_sent(self):
        s = self.sim
        self.assertEqual(s.ledger.status[("E3", 0)], "HELD")
        held = [r for r in s.ledger.outbox if r["eventId"] == "E3"][-1]
        self.assertEqual(held["blockedBy"], "E2")
        self.assertEqual([e for _, e, _ in s.provider.sent["C123"]], ["E1"])

    def test_other_customers_unaffected(self):
        s = self.sim
        self.assertTrue(all(s.ledger.status[(e["id"], 0)] == "ACCEPTED" for e in self.others))
        self.assertEqual(s.broker.lag("contact.requested"), 0, "no partition blocked, no offset stuck")
        self.assertLess(s.now, 12_000, "20,000 events at 20 x 90 req/s drain in about 11 s")

    def test_fix_releases_in_order_exactly_once(self):
        s = self.sim
        s.operator_fix("C123", {"appointmentTime": "2026-12-09T10:30:00Z"}, "oncall@t-042", "CRM-4411")
        # E4 arrives right after the release: it must queue behind E2 rev 1 and E3, not overtake them
        s.publish([event("E4", "T-042", "C123", 44, s.now, template=APPT, params=FULL)])
        s.run(s.now + 30_000)
        self.assertEqual(s.provider.sent["C123"], [(41, "E1", 0), (42, "E2", 1), (43, "E3", 0), (44, "E4", 0)])
        self.assertEqual(s.ledger.status[("E2", 1)], "ACCEPTED")
        self.assertEqual(s.ledger.status[("E3", 0)], "ACCEPTED")
        self.assertNotIn("C123", s.keys.parked)
        self.assertEqual(s.keys.deferred["C123"], 0, "C123 back to ACTIVE")
        self.assertEqual(s.ledger.audit[-1]["action"], "FIX")
        self.assert_invariants(s, self.published)

    def test_skip_releases_e3_without_e2(self):
        s = self.sim
        s.operator_skip("C123", "oncall@t-042", "superseded by E3")
        s.run(s.now + 30_000)
        self.assertEqual(s.ledger.status[("E2", 0)], "REJECTED", "E2 keeps its one terminal result")
        self.assertEqual([e for _, e, _ in s.provider.sent["C123"]], ["E1", "E3"])
        self.assert_invariants(s, self.published)

    def test_skip_with_discard_held_ends_e3_as_skipped(self):
        s = self.sim
        s.operator_skip("C123", "oncall@t-042", "consent withdrawn by phone", discard_held=True)
        s.publish([event("E4", "T-042", "C123", 44, s.now + 10, template=APPT, params=FULL)])
        s.run(s.now + 30_000)
        self.assertEqual(s.ledger.status[("E3", 0)], "SKIPPED")
        self.assertEqual([e for _, e, _ in s.provider.sent["C123"]], ["E1", "E4"], "C123 is active again")
        self.assert_invariants(s, self.published)

    def test_crm_correction_releases_in_order(self):
        e2_fixed = dict(self.c123[1], parameters=FULL, revision=1, time=self.sim.now)
        self.sim.publish([e2_fixed])
        self.sim.run(self.sim.now + 30_000)
        self.assertEqual(self.sim.ledger.status[("E2", 1)], "ACCEPTED")
        self.assertEqual(self.sim.ledger.status[("E3", 0)], "ACCEPTED")
        self.assertEqual([seq for seq, _, _ in self.sim.provider.sent["C123"]], [41, 42, 43])
        self.assertEqual(self.sim.ledger.audit[-1]["actor"], "crm-publisher")
        self.assert_invariants(self.sim, self.published + [e2_fixed])

    def test_invalid_crm_correction_keeps_the_customer_parked(self):
        still_bad = dict(self.c123[1], revision=1, time=self.sim.now)
        self.sim.publish([still_bad])
        self.sim.run(self.sim.now + 10_000)
        self.assertEqual(self.sim.ledger.status[("E2", 1)], "REJECTED")
        self.assertIn("C123", self.sim.keys.parked)
        self.assertEqual(self.sim.keys.parked["C123"].blocking["revision"], 1)
        self.assert_invariants(self.sim, self.published + [still_bad])

    def test_correction_after_a_skip_is_never_sent(self):
        self.sim.operator_skip("C123", "oncall", "superseded by a phone call")
        self.sim.run(self.sim.now + 30_000)
        late = dict(self.c123[1], parameters=FULL, revision=1, time=self.sim.now)
        self.sim.publish([late])
        self.sim.run(self.sim.now + 10_000)
        self.assertEqual(self.sim.ledger.status[("E2", 1)], "SKIPPED")
        self.assertEqual([seq for seq, _, _ in self.sim.provider.sent["C123"]], [41, 43])
        self.assert_invariants(self.sim, self.published + [late])

    def test_invalid_fix_changes_nothing(self):
        with self.assertRaises(ValueError):
            self.sim.operator_fix("C123", {"clinicName": "York"}, "oncall@t-042", "wrong field")
        self.assertIn("C123", self.sim.keys.parked)


class Burst(Base):
    """3,000/s for 2 minutes on top of 1,000/s: the provider limit holds, memory stays bounded."""

    def test_burst_is_absorbed_by_the_broker_not_memory(self):
        cfg = Config()
        s = Sim(cfg)
        evs = background(360_000, 0, 3_000, tenants=20)     # 120 s at 3,000/s, 20 tenants
        s.publish(evs)
        s.run(400_000, sample_every_ms=5_000)
        self.assertEqual(s.provider.http_429, 0, "client limiter keeps every tenant under 100 req/s")
        peak_memory = max(p["in_memory"] for p in s.series)
        self.assertLessEqual(peak_memory, 2 * cfg.partitions * cfg.buffer_cap)
        peak_lag = max(p["lag"] for p in s.series)
        self.assertGreater(peak_lag, 100_000, "the backlog waits in Kafka retention")
        self.assertLess(s.now, 210_000, "drains at 20 x 90 = 1,800 req/s: 360k in about 200 s")
        self.assert_invariants(s, evs)


class Outage(Base):
    """Provider down: breakers open, nothing burns retries, nothing fails, everything drains after."""

    def test_outage_holds_backlog_and_recovers_without_loss(self):
        s = Sim()
        s.provider.outages.append((5_000, 125_000))          # 2 minutes (30 min in production)
        evs = background(60_000, 0, 400, tenants=20)
        s.publish(evs)
        s.run(600_000, sample_every_ms=5_000)
        self.assertGreater(s.breaker.opened, 0)
        self.assertFalse([k for k, v in s.ledger.status.items() if v == "FAILED"], "outage time burns no attempts")
        self.assertTrue(all(s.ledger.status[(e["id"], 0)] == "ACCEPTED" for e in evs))
        during = [p for p in s.series if 30 <= p["t_s"] <= 120]
        self.assertTrue(all(p["breakers_open"] == 20 for p in during))
        self.assertLessEqual(max(p["in_memory"] for p in s.series), 2 * s.cfg.partitions * s.cfg.buffer_cap)
        self.assert_invariants(s, evs)


class CrashMidFlight(Base):
    """A worker dies after the provider accepted but before the outcome was recorded."""

    def test_redelivery_after_crash_is_idempotent(self):
        s = Sim()
        evs = background(2_000, 0, 500, tenants=4)
        s.publish(evs)
        crashed = []

        def crash_once(sim):
            if not crashed and sim.now >= 1_500:
                busy = [w for w in sim.workers if w.busy]
                busy[0].crash()
                crashed.append(sim.now)

        s.run(60_000, on_tick=crash_once)
        self.assertTrue(crashed)
        self.assertGreater(s.provider.idempotent_replays, 0, "re-sent with the same Idempotency-Key")
        self.assertTrue(all(s.ledger.status[(e["id"], 0)] == "ACCEPTED" for e in evs))
        self.assert_invariants(s, evs)


class CrashHoldingTheProbe(Base):
    """The worker carrying a half-open breaker's only probe dies: the tenant must not stay blocked.

    Found by the property-based tests. With the probe as a flag, it stayed set forever and every
    event of the tenant waited in SENDING. As a 5 s lease it lapses and the next worker probes.
    """

    def test_lost_probe_lapses_and_the_tenant_drains(self):
        s = Sim(Config(partitions=4))
        evs = [event(f"P{c}", "T-0", f"K{c}", 1, 0) for c in range(4)]
        s.provider.timeouts.append((0, 361))                 # opens the breaker
        s.publish(evs)
        crashed = []

        def crash_the_prober(sim):
            if not crashed and sim.breaker.state["T-0"] == "HALF_OPEN" and any(w.busy for w in sim.workers):
                next(w for w in sim.workers if w.busy).crash()
                crashed.append(sim.now)

        s.run(12_000, stop_when_idle=False, on_tick=crash_the_prober)
        s.run(s.now + 60_000)
        self.assertTrue(crashed, "the scenario must crash the worker holding the probe")
        self.assertTrue(all(s.ledger.status[(e["id"], 0)] == "ACCEPTED" for e in evs))
        self.assert_invariants(s, evs)


class RelayStopped(Base):
    """The CDC relay stops: fetching pauses, the outbox stays bounded, nothing is lost."""

    def test_outbox_is_bounded_while_the_relay_is_down(self):
        cfg = Config(outbox_pause_rows=5_000, outbox_resume_rows=1_000)
        s = Sim(cfg)
        s.relay_down.append((2_000, 32_000))
        evs = background(30_000, 0, 1_000)
        s.publish(evs)
        s.run(300_000, sample_every_ms=1_000)
        in_memory_cap = 2 * cfg.partitions * cfg.buffer_cap
        self.assertLessEqual(s.max_unrelayed, cfg.outbox_pause_rows + in_memory_cap)
        during = [p for p in s.series if 10 <= p["t_s"] <= 30]
        self.assertTrue(all(p["lag"] > 0 for p in during), "the backlog waits in Kafka")
        self.assertTrue(all(s.ledger.status[(e["id"], 0)] == "ACCEPTED" for e in evs))
        self.assert_invariants(s, evs)


class HotCustomer(Base):
    """A CRM loop floods one customer; its partition neighbours keep their latency."""

    def test_one_customer_flood_is_bounded_and_ordered(self):
        s = Sim()
        flood = [event(f"F{i}", "T-H", "K-HOT", i + 1, i) for i in range(600)]          # 1,000/s, one key
        others = background(2_000, 0, 200, tenants=10, prefix="N")
        s.publish(flood + others)
        s.run(400_000)
        self.assertGreater(s.metrics["redirected_to_deferred"], 0, "the flood leaves memory")
        self.assertLessEqual(max(w.max_buffered for w in s.workers), s.cfg.buffer_cap)
        lat = sorted(l for t, l in s.latencies if t != "T-H")
        self.assertLess(lat[int(0.99 * len(lat))], 2_000, "neighbours unaffected")
        self.assertEqual([seq for seq, _, _ in s.provider.sent["K-HOT"]], list(range(1, 601)))
        self.assert_invariants(s, flood + others)


class TenantWideFault(Base):
    """A tenant's template is withdrawn: every one of its events fails validation the same way."""

    RETIRED = ("tmpl_retired", 2)

    def tearDown(self):
        TEMPLATES.pop(self.RETIRED, None)

    def test_tenant_is_quarantined_instead_of_parking_every_customer(self):
        s = Sim()
        bad = [event(f"Q{i}", "T-BAD", f"Q-cust-{i}", 1, i * 10, template=self.RETIRED) for i in range(300)]
        healthy = background(3_000, 0, 500)
        s.publish(bad + healthy)
        s.run(15_000, stop_when_idle=False)
        self.assertIn("T-BAD", s.quarantined)
        parked = sum(1 for c in s.keys.parked if c.startswith("Q-"))
        self.assertLess(parked, 2 * s.cfg.quarantine_customers, "a few customers park, not 300")
        held = [r for r in s.ledger.outbox if r["reason"] == "TENANT_QUARANTINED"]
        self.assertGreater(len(held), 250)
        self.assertTrue(all(s.ledger.status[(e["id"], 0)] == "ACCEPTED" for e in healthy), "others unaffected")
        self.assert_invariants(s, bad + healthy)

        TEMPLATES[self.RETIRED] = {"required": {"firstName"}, "channels": {"SMS"}}   # re-approved
        s.operator_lift_quarantine("T-BAD", "oncall", "template re-approved by the provider")
        s.run(60_000)
        released = [e for e in bad if e["customerId"] not in s.keys.parked]
        self.assertTrue(all(s.ledger.status[(e["id"], 0)] == "ACCEPTED" for e in released))
        self.assertNotIn("T-BAD", s.quarantined)
        self.assert_invariants(s, bad + healthy)


class CohortFix(Base):
    """A CRM release drops `clinicName` for one tenant: 40 customers park, fixed as one cohort."""

    def test_cohort_fix_needs_two_people_and_releases_in_order(self):
        s = Sim(Config(quarantine_customers=1_000))        # isolate the cohort path from quarantine
        missing = {"firstName": "Asha", "appointmentTime": "2026-12-09T10:30:00Z"}
        evs = []
        for i in range(40):
            evs.append(event(f"P{i}a", "T-7", f"P-cust-{i}", 1, i * 10, template=APPT, params=missing))
            evs.append(event(f"P{i}b", "T-7", f"P-cust-{i}", 2, 1_000 + i * 10, template=APPT, params=FULL))
        # P-odd also lacks appointmentTime, so the shared patch cannot fix it: it must stay parked.
        evs.append(event("P-odd", "T-7", "P-cust-odd", 1, 0, template=APPT, params={"firstName": "Asha"}))
        s.publish(evs)
        s.run(10_000)
        cohort = sorted(c for c in s.keys.parked if c.startswith("P-cust-"))
        self.assertEqual(len(cohort), 41)
        with self.assertRaises(PermissionError):
            s.operator_resolve_cohort(cohort, {"clinicName": "Leeds"}, "ana", "ana", "same person")
        released, failed = s.operator_resolve_cohort(cohort, {"clinicName": "Leeds"}, "ana", "ben",
                                                     "CRM release 4.2 dropped clinicName; single clinic")
        self.assertEqual((len(released), failed), (40, ["P-cust-odd"]), "one bad customer does not stop the rest")
        s.run(s.now + 30_000)
        for i in range(40):
            self.assertEqual([q for q, _, _ in s.provider.sent[f"P-cust-{i}"]], [1, 2])
        self.assertIn("P-cust-odd", s.keys.parked)
        self.assert_invariants(s, evs)


class LostResponses(Base):
    """Calls time out, then an outage outlasts the provider's idempotency window (A3)."""

    @staticmethod
    def scenario(resend_cutoff_ms):
        cfg = Config(idempotency_window_ms=5_000, resend_cutoff_ms=resend_cutoff_ms, max_attempts=50)
        s = Sim(cfg)
        s.provider.timeouts.append((1_000, 1_500))      # delivered, responses lost
        s.provider.outages.append((1_500, 9_000))       # retries wait past the 5 s window
        evs = [event(f"L{i}", "T-1", f"L-cust-{i}", 1, 1_000 + 10 * i) for i in range(40)]
        s.publish(evs)
        s.run(200_000)
        return s, evs

    def test_unanswered_calls_are_not_retried_past_the_cutoff(self):
        s, evs = self.scenario(resend_cutoff_ms=4_000)
        unknown = [e for e in evs if s.ledger.status[(e["id"], 0)] == "FAILED"]
        self.assertTrue(unknown, "some calls went unanswered")
        self.assertEqual(s.metrics["outcome_unknown"], len(unknown))
        self.assertTrue(all(e["customerId"] in s.keys.parked for e in unknown), "an operator decides")
        self.assert_invariants(s, evs)

    def test_without_the_cutoff_a_late_retry_duplicates(self):
        s, _ = self.scenario(resend_cutoff_ms=10 ** 9)
        sent = Counter(eid for log in s.provider.sent.values() for _, eid, _ in log)
        self.assertTrue([e for e, n in sent.items() if n > 1], "the rule is what prevents this")


class HotTenant(Base):
    """One tenant floods; other tenants keep their latency (deferred lane, per-tenant limits)."""

    def test_hot_tenant_does_not_starve_others(self):
        s = Sim()
        hot = [event(f"H{i}", "T-HOT", f"hot-{i}", 1, i // 2) for i in range(20_000)]   # 2,000/s
        cool = background(2_000, 0, 200, tenants=10, prefix="C")
        s.publish(hot + cool)
        s.run(400_000)
        self.assertGreater(s.metrics["redirected_to_deferred"], 0)
        cool_lat = sorted(lat for t, lat in s.latencies if t != "T-HOT")
        p99 = cool_lat[int(0.99 * len(cool_lat))]
        self.assertLess(p99, 2_000, "other tenants stay near provider latency")
        self.assertLessEqual(s.provider.max_rate["T-HOT"], 100)
        self.assert_invariants(s, hot + cool)


class PolicyOutcomes(Base):
    def test_revoked_consent_is_suppressed_and_customer_continues(self):
        s = Sim()
        evs = [event("P1", "T-1", "K1", 1, 0), event("P2", "T-1", "K1", 2, 1, purpose="MARKETING"),
               event("P3", "T-1", "K1", 3, 2)]
        s.consent_revoked[("K1", "SMS", "MARKETING")] = True    # crm.consent.changed.v1 wins
        s.publish(evs)
        s.run(10_000)
        self.assertEqual([s.ledger.status[(e, 0)] for e in ("P1", "P2", "P3")], ["ACCEPTED", "SUPPRESSED", "ACCEPTED"])
        self.assertNotIn("K1", s.keys.parked, "policy outcomes never park")
        self.assert_invariants(s, evs)

    def test_independent_tenant_lets_e3_proceed(self):
        s = Sim()
        s.ordering_policy["T-9"] = "INDEPENDENT"
        evs = [event("I1", "T-9", "K9", 1, 0, template=("missing", 1)), event("I2", "T-9", "K9", 2, 5)]
        s.publish(evs)
        s.run(10_000)
        self.assertEqual([s.ledger.status[(e, 0)] for e in ("I1", "I2")], ["REJECTED", "ACCEPTED"])
        self.assertNotIn("K9", s.keys.parked)
        self.assertEqual(len(s.dlq), 1)
        self.assert_invariants(s, evs)

    def test_provider_422_parks_with_catalogue_code(self):
        s = Sim()
        s.provider.reject_ids.add("R1")
        evs = [event("R1", "T-1", "K5", 1, 0), event("R2", "T-1", "K5", 2, 5)]
        s.publish(evs)
        s.run(10_000)
        self.assertEqual(s.dlq[0]["reason"], "PROVIDER_REJECTED")
        self.assertEqual(s.ledger.status[("R2", 0)], "HELD")
        self.assert_invariants(s, evs)

    def test_expired_event_is_not_sent(self):
        s = Sim()
        s.provider.outages.append((0, 8_000))
        evs = [event("X1", "T-1", "K2", 1, 0, ttl_ms=3_000)]
        s.publish(evs)
        s.run(30_000)
        self.assertEqual(s.ledger.status[("X1", 0)], "EXPIRED")
        self.assertEqual(s.provider.sent["K2"], [])

    def test_stale_sequence_is_dropped(self):
        s = Sim()
        evs = [event("S2", "T-1", "K3", 2, 0), event("S1", "T-1", "K3", 1, 3_000)]
        s.publish(evs)
        s.run(10_000)
        self.assertEqual(s.metrics["stale_sequence_dropped"], 1)
        self.assertEqual(s.ledger.status[("S1", 0)], "SKIPPED", "the CRM still gets a terminal result")
        self.assertEqual([e for _, e, _ in s.provider.sent["K3"]], ["S2"])
        self.assert_invariants(s, evs)

    def test_park_overflow_is_bounded(self):
        cfg = Config(park_cap=5)
        s = Sim(cfg)
        evs = [event("Y0", "T-1", "K4", 1, 0, template=("missing", 1))]
        evs += [event(f"Y{i}", "T-1", "K4", i + 1, 100 + i) for i in range(1, 9)]
        s.publish(evs)
        s.run(10_000)
        statuses = Counter(s.ledger.status[(e["id"], 0)] for e in evs[1:])
        self.assertEqual(statuses, Counter({"HELD": 5, "REJECTED": 3}))
        self.assert_invariants(s, evs)

    def test_reused_event_id_is_sent_once_and_flagged(self):
        s = Sim()
        first = event("R1", "T-1", "K11", 1, 0, params={"firstName": "Asha"})
        reused = event("R1", "T-1", "K11", 1, 3_000, params={"firstName": "Ravi"})    # same id, new content
        redelivered = dict(first, time=4_000)                                         # identical copy
        s.publish([first, reused, redelivered])
        s.run(10_000)
        self.assertEqual(s.provider.accepted, 1)
        self.assertEqual(s.metrics["event_id_conflicts"], 1, "only the changed copy is flagged")
        self.assert_invariants(s, [first])

    def test_erasure_suppresses_held_and_queued_events(self):
        s = Sim()
        evs = [event("Z1", "T-1", "K12", 1, 0, template=("missing", 1)),      # parks K12
               event("Z2", "T-1", "K12", 2, 10),                               # held behind Z1
               event("Z3", "T-1", "K12", 3, 5_000)]                            # still in the broker
        s.publish(evs)
        s.run(2_000, stop_when_idle=False)
        self.assertEqual(s.ledger.status[("Z2", 0)], "HELD")
        s.erase_customer("K12")
        s.run(20_000)
        self.assertEqual(s.ledger.status[("Z2", 0)], "SUPPRESSED")
        self.assertEqual(s.ledger.status[("Z3", 0)], "SUPPRESSED")
        self.assertNotIn("K12", s.provider.sent, "nothing reaches an erased customer")
        self.assertNotIn("K12", s.keys.parked)
        self.assert_invariants(s, evs)

    def test_reason_codes_are_from_the_catalogue(self):
        catalogue = set(re.findall(r"^\| `([A-Z_]+)` \| [A-Z]+ \|", CONTRACTS_README.read_text(), flags=re.M))
        s = Sim()
        s.provider.reject_ids.add("Q1")
        evs = [event("Q1", "T-1", "K6", 1, 0), event("Q2", "T-1", "K6", 2, 5),
               event("Q3", "T-2", "K7", 1, 0, template=("missing", 1)), event("Q4", "T-3", "K8", 2, 0),
               event("Q5", "T-3", "K8", 1, 2_000), event("Q6", "T-4", "K10", 1, 0, consent="DENIED")]
        s.publish(evs)
        s.run(10_000)
        s.operator_skip("K6", "oncall", "duplicate booking", discard_held=True)
        used = {r["reason"] for r in s.ledger.outbox if r["reason"]}
        self.assertGreaterEqual(len(used), 5)
        self.assertTrue(used <= catalogue, used - catalogue)

    def test_every_status_is_from_the_contract(self):
        allowed = TERMINAL | {"HELD"}
        s = Sim()
        evs = background(500, 0, 500)
        s.publish(evs)
        s.run(10_000)
        self.assertTrue({r["status"] for r in s.ledger.outbox} <= allowed)


if __name__ == "__main__":
    unittest.main()
