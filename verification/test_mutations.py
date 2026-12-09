"""Mutation tests: the property test must fail when a safety rule is removed from the model.

A test suite that passes proves little unless it can fail. Each mutant below deletes one rule
the design depends on, loads the changed model as a separate module, and runs the property test
against it. The test passes only if the property test catches the mutant. Shrinking is off: the
first counterexample is enough to show the bug is caught.
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from hypothesis import Phase, given, settings

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import test_properties  # noqa: E402

SOURCE = (HERE / "adapter_model.py").read_text()

MUTANTS = {
    "parking disabled at both guards": [
        ('if cust in s.keys.parked or env["tenantId"] in s.quarantined:', "if False:"),
        ("if cust in s.keys.parked or tenant in s.quarantined:   # parked while queued -> hold", "if False:"),
    ],
    "terminal events not deduplicated": [
        ('if (status in TERMINAL or status == "HELD" or key_of(env) in self.lane_ids',
         'if (status == "HELD" or key_of(env) in self.lane_ids'),
    ],
    "consent revocation ignored": [
        ('if env["consent"] != "GRANTED" or s.consent_revoked.get((cust, env["channel"], env["purpose"])):',
         'if env["consent"] != "GRANTED":'),
    ],
    "erased customer's buffered events still sent": [
        ("                if cust in s.erased:                                # erased while buffered",
         "                if False:"),
    ],
}


def mutant_model(name: str) -> types.ModuleType:
    source = SOURCE
    for old, new in MUTANTS.get(name, []):
        if source.count(old) != 1:
            raise LookupError(f"mutant {name!r} no longer matches the model: {old!r}")
        source = source.replace(old, new)
    module = types.ModuleType("adapter_model_mutant")
    sys.modules[module.__name__] = module                  # dataclasses resolve types through it
    exec(compile(source, f"<mutant: {name}>", "exec"), module.__dict__)
    return module


class Mutants(unittest.TestCase):
    def run_property_test(self, model: types.ModuleType) -> None:
        inner = test_properties.GeneratedWorkloads.test_invariants_hold_for_any_workload.hypothesis.inner_test
        run = settings(max_examples=300, deadline=None, derandomize=True, database=None,
                       phases=[Phase.generate])(given(test_properties.workloads())(inner))
        with mock.patch.multiple(test_properties, Sim=model.Sim, Config=model.Config):
            run(test_properties.GeneratedWorkloads())

    def test_control_the_unchanged_model_passes_the_same_run(self):
        self.run_property_test(mutant_model("unchanged"))   # no edits: a copy loaded the same way

    def test_every_mutant_fails_the_property_test(self):
        for name in MUTANTS:
            with self.subTest(mutant=name):
                with self.assertRaises(AssertionError, msg="the property test did not catch this mutant"):
                    self.run_property_test(mutant_model(name))


if __name__ == "__main__":
    unittest.main()
