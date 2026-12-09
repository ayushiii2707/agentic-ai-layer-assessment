"""Property-based tests: invariants I1-I5 hold for generated workloads, not just chosen ones.

The scenario tests check situations someone thought of. Here Hypothesis generates the
situations: several customers and tenants with random sequences, poison events of every kind,
provider outages, lost responses, 422s, worker crashes, consent revocations, erasures and tenant
quarantines, then an operator fix, skip, cohort fix or CRM correction, in random order and timing.
Before and after the operator acts, the invariants of `assert_invariants` must hold, and two
compliance checks: a revoked consent is never sent to (C1), and an erased customer gets nothing
more (C2). When one fails, Hypothesis shrinks the workload to the smallest one that still fails,
which is the counterexample to read.

The runs are derandomized, so CI is deterministic; `HYPOTHESIS_PROFILE=deep` explores more.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parent))

from adapter_model import Config, Sim, event  # noqa: E402
from test_scenarios import APPT, FULL, Base  # noqa: E402

settings.register_profile("ci", max_examples=300, deadline=None, derandomize=True,
                          suppress_health_check=[HealthCheck.too_slow])
settings.register_profile("deep", max_examples=1_000, deadline=None,
                          suppress_health_check=[HealthCheck.too_slow])
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

KINDS = ("ok", "ok", "ok", "missing_param", "unknown_template", "consent_denied", "provider_422")


@st.composite
def workloads(draw):
    customers = draw(st.integers(2, 6))
    tenants = draw(st.integers(1, 3))                   # one tenant makes quarantines hold events
    events = []
    for c in range(customers):
        tenant = f"T-{draw(st.integers(0, tenants - 1))}"
        count = draw(st.integers(1, 6))
        seqs = sorted(draw(st.lists(st.integers(1, 30), min_size=count, max_size=count, unique=True)))
        for seq in seqs:
            kind = draw(st.sampled_from(KINDS))
            t = draw(st.integers(0, 4_000))
            eid = f"G{c}-{seq}"
            if kind == "missing_param":
                env = event(eid, tenant, f"K{c}", seq, t, template=APPT, params={"firstName": "Asha"})
            elif kind == "unknown_template":
                env = event(eid, tenant, f"K{c}", seq, t, template=("retired", 9))
            elif kind == "consent_denied":
                env = event(eid, tenant, f"K{c}", seq, t, consent="DENIED")
            else:
                env = event(eid, tenant, f"K{c}", seq, t, template=APPT, params=FULL)
            events.append((env, kind == "provider_422"))
    # Events of one customer are published in sequence order, as the CRM's key guarantees.
    by_customer = {}
    for env, reject in events:
        by_customer.setdefault(env["customerId"], []).append((env, reject))
    published = []
    for items in by_customer.values():
        times = sorted(e["time"] for e, _ in items)
        for (env, reject), t in zip(sorted(items, key=lambda x: x[0]["sequence"]), times):
            published.append((dict(env, time=t), reject))
    faults = {
        "outage": draw(st.none() | st.tuples(st.integers(0, 3_000), st.integers(200, 8_000))),
        "lost": draw(st.none() | st.tuples(st.integers(0, 3_000), st.integers(50, 1_000))),
        "crash_at": draw(st.none() | st.integers(100, 5_000)),
        "redeliver": draw(st.booleans()),
        "revoke": draw(st.booleans()),
        "erase_at": draw(st.none() | st.integers(0, 6_000)),
        "quarantine": draw(st.booleans()),             # a low threshold, so tenants can trip it
        "correction_valid": draw(st.booleans()),       # an invalid one becomes the new blocking revision
        "resolve": draw(st.sampled_from(["fix", "skip", "skip_discard", "crm_correction", "cohort", "none"])),
    }
    return published, faults


class GeneratedWorkloads(Base):
    @given(workloads())
    def test_invariants_hold_for_any_workload(self, workload):
        published, faults = workload
        s = Sim(Config(partitions=4, quarantine_customers=2 if faults["quarantine"] else 1_000))
        envs = [env for env, _ in published]
        for env, reject in published:
            if reject:
                s.provider.reject_ids.add(env["id"])
        if faults["outage"]:
            start, length = faults["outage"]
            s.provider.outages.append((start, start + length))
        if faults["lost"]:
            start, length = faults["lost"]
            s.provider.timeouts.append((start, start + length))
        revoked = None
        if faults["revoke"]:
            first = envs[0]
            revoked = (first["customerId"], first["channel"], first["purpose"])
            s.consent_revoked[revoked] = True
        extra = [dict(e, time=e["time"] + 2_500) for e in envs[::3]] if faults["redeliver"] else []
        s.publish(envs + extra)

        crashed, erasure = [], {}
        erase_target = envs[-1]["customerId"]

        def faults_on_tick(sim):
            if faults["crash_at"] is not None and not crashed and sim.now >= faults["crash_at"]:
                busy = [w for w in sim.workers if w.busy]
                if busy:
                    busy[0].crash()
                    crashed.append(sim.now)
            if faults["erase_at"] is not None and not erasure and sim.now >= faults["erase_at"]:
                erasure["sent"] = len(sim.provider.sent.get(erase_target, []))   # mid-run: events may be buffered
                sim.erase_customer(erase_target)

        s.run(12_000, stop_when_idle=False, on_tick=faults_on_tick)
        self.assert_invariants(s, envs, settled=False)       # I1-I3 and I5 hold mid-run too
        for tenant in sorted(s.quarantined):              # the tenant-level cause is fixed first
            s.operator_lift_quarantine(tenant, "oncall", "generated lift")
        parked = sorted(s.keys.parked)
        if faults["resolve"] == "cohort" and parked:
            with self.assertRaises(PermissionError):         # nobody approves their own cohort
                s.operator_resolve_cohort(parked, FULL, "oncall", "oncall", "generated cohort")
            self.assertEqual(sorted(s.keys.parked), parked, "a refused cohort changes nothing")
            s.operator_resolve_cohort(parked, FULL, "oncall", "lead", "generated cohort")
        for customer in sorted(s.keys.parked) if faults["resolve"] != "cohort" else []:
            if faults["resolve"] == "crm_correction":
                blocking = s.keys.parked[customer].blocking
                params = FULL if faults["correction_valid"] else {"firstName": "Asha"}
                s.upstream_correction(customer, {**blocking, "templateId": APPT[0], "templateVersion": APPT[1],
                                                 "parameters": params, "revision": blocking["revision"] + 1}, s.now)
            elif faults["resolve"] == "fix":
                try:
                    s.operator_fix(customer, FULL, "oncall", "generated fix")
                except ValueError:
                    s.operator_skip(customer, "oncall", "cannot be fixed")
            elif faults["resolve"] in ("skip", "skip_discard"):
                s.operator_skip(customer, "oncall", "generated skip", discard_held=faults["resolve"] == "skip_discard")
        s.run(s.now + 120_000)
        self.assert_invariants(s, envs)
        by_id = {e["id"]: e for e in envs}
        if revoked:                                          # C1: revoked consent wins
            sent = [eid for _, eid, _ in s.provider.sent.get(revoked[0], [])
                    if (by_id[eid]["channel"], by_id[eid]["purpose"]) == revoked[1:]]
            self.assertFalse(sent, "C1: sent after consent was revoked")
        if erasure:                                          # C2: nothing is sent after erasure
            self.assertEqual(len(s.provider.sent.get(erase_target, [])), erasure["sent"], "C2: sent after erasure")


if __name__ == "__main__":
    unittest.main()
