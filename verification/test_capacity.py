"""The capacity document quotes exactly the figures the capacity model computes."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import capacity  # noqa: E402

DOC = HERE.parent / "docs" / "capacity.md"


class CapacityDocument(unittest.TestCase):
    def setUp(self):
        self.doc = DOC.read_text()
        self.computed = {f.text() for f in capacity.figures()}

    def test_every_computed_figure_is_documented(self):
        for f in capacity.figures():
            with self.subTest(figure=f.key):
                self.assertIn(f"**{f.text()}**", self.doc)

    def test_every_documented_figure_is_computed(self):
        quoted = re.findall(r"^\|[^|\n]+\| \*\*([^*]+)\*\* \|", self.doc, flags=re.M)
        self.assertGreater(len(quoted), 20)
        for value in quoted:
            with self.subTest(value=value):
                self.assertIn(value, self.computed)

    def test_limiter_never_exceeds_the_provider_limit(self):
        self.assertLessEqual(capacity.CLIENT_RPS + capacity.CLIENT_BURST, capacity.PROVIDER_LIMIT_RPS)

    def test_dedup_horizon_outlives_retention(self):
        self.assertGreater(capacity.DEDUP_D, capacity.RETENTION_D)   # assumption A8

    def test_aggregate_egress_exceeds_input(self):
        self.assertGreater(capacity.TENANTS * capacity.CLIENT_RPS, capacity.INPUT_RPS)   # assumption A1


if __name__ == "__main__":
    unittest.main()
