"""Diagram tests: generated files are in sync with their spec and are well-formed."""
from __future__ import annotations

import re
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "src"))

import flows  # noqa: E402

SVG_NS = "{http://www.w3.org/2000/svg}"


class Diagrams(unittest.TestCase):
    def test_generated_files_match_spec(self):
        for name, content in flows.render_all().items():
            with self.subTest(file=name):
                self.assertEqual((HERE / name).read_text(), content, "run `python3 diagrams/src/flows.py`")

    def test_every_svg_is_well_formed_and_titled(self):
        for path in sorted(HERE.glob("*.svg")):
            with self.subTest(file=path.name):
                root = ET.parse(path).getroot()
                self.assertEqual(root.tag, f"{SVG_NS}svg")
                self.assertIsNotNone(root.find(f"{SVG_NS}title"), "accessible title")

    def test_mermaid_and_svg_number_the_same_steps(self):
        for name in flows.DIAGRAMS:
            mmd = (HERE / f"{name}.mmd").read_text()
            svg = (HERE / f"{name}.svg").read_text()
            arrows = len(re.findall(r"^\s+\w+-{1,2}>>\w+:", mmd, flags=re.M))
            badges = len(re.findall(r'class="num"', svg))
            with self.subTest(diagram=name):
                self.assertEqual(arrows, badges)

    def test_poison_diagram_covers_the_mandatory_scenario(self):
        text = (HERE / "poison-message.mmd").read_text()
        for must in ("E1", "E2", "E3", "20,000", "REJECTED", "HELD", "PARKED", "sequence order",
                     "REJECTED (terminal)", "Idempotency-Key"):
            with self.subTest(term=must):
                self.assertIn(must, text)

    def test_delivery_states_cover_every_result_status(self):
        import json
        schema = json.loads((HERE.parent / "contracts" / "schemas" / "delivery-result.v1.schema.json").read_text())
        statuses = re.findall(r'"enum": \[("ACCEPTED".*?)\]', json.dumps(schema))[0]
        mmd = (HERE / "delivery-states.mmd").read_text()
        for status in re.findall(r'"([A-Z]+)"', statuses):
            with self.subTest(status=status):
                self.assertIn(f'"{status}', mmd)

    def test_state_diagrams_cover_the_documented_states(self):
        must = {"customer-states": ("PARKED", "DEFERRED", "ERASED", "QUARANTINED", "count reaches 0",
                                    "operator lift", "ACTIVE --> ERASED"),
                "assistant-loop": ("VERIFYING", "V1–V7", "second person approves", "DISCARDED")}
        for name, terms in must.items():
            text = (HERE / f"{name}.mmd").read_text()
            for term in terms:
                with self.subTest(diagram=name, term=term):
                    self.assertIn(term, text)

    def test_required_submission_diagrams_exist(self):
        for name in ("component", "normal-flow", "poison-message"):
            for ext in ("svg", "mmd"):
                with self.subTest(file=f"{name}.{ext}"):
                    self.assertTrue((HERE / f"{name}.{ext}").is_file())


class Charts(unittest.TestCase):
    """The backlog charts are exactly what the reference model produces (about 30 s)."""

    def test_charts_match_a_fresh_model_run(self):
        import charts
        for name, content in charts.render_all().items():
            with self.subTest(file=name):
                self.assertEqual((HERE / name).read_text(), content, "run `python3 diagrams/src/charts.py`")


if __name__ == "__main__":
    unittest.main()
