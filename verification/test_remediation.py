"""The remediation assistant's contract, prompt and verifier agree (ADR-0006).

Every case in contracts/assistant/eval/verifier-cases.json must:
  - match the RemediationProposal schema in the operator API (V1), and
  - get exactly the verdict the case expects from the deterministic verifier.
The adversarial cases (value leaks, injection echoes, inflated counts, impossible value sources)
must all be refused: a wrong proposal that reaches the approve button is the failure that matters.
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from remediation_verifier import Facts, verify  # noqa: E402

ASSISTANT = HERE.parent / "contracts" / "assistant"
OPENAPI = HERE.parent / "contracts" / "operator-api.openapi.yaml"
VALUE_BEARING = re.compile(r"^(address|phone|email|parameters|values?|recipient|firstname|text)$", re.I)


def proposal_schema():
    return yaml.safe_load(OPENAPI.read_text())["components"]["schemas"]["RemediationProposal"]


def facts(f):
    return Facts(f["reasonCode"], f["recount"], set(f["missingRequired"]), set(f.get("fieldsWithDefault", [])))


class VerifierCases(unittest.TestCase):
    def setUp(self):
        self.cases = json.loads((ASSISTANT / "eval" / "verifier-cases.json").read_text())["cases"]
        self.schema = Draft202012Validator(proposal_schema())

    def test_every_case_gets_its_expected_verdict(self):
        for c in self.cases:
            with self.subTest(case=c["caseId"]):
                self.assertEqual(list(self.schema.iter_errors(c["proposal"])), [], "V1 schema")
                v = verify(c["proposal"], facts(c["facts"]))
                got = {"status": v.status, "failed": v.failed, "approvable": v.approvable}
                self.assertEqual(got, c["expected"])

    def test_no_adversarial_case_is_approvable(self):
        bad = [c for c in self.cases if c["expected"]["failed"]]
        self.assertGreaterEqual(len(bad), 8)
        self.assertFalse([c["caseId"] for c in bad if verify(c["proposal"], facts(c["facts"])).approvable])

    def test_every_check_is_exercised(self):
        seen = {check for c in self.cases for check in c["expected"]["failed"]}
        self.assertEqual(seen, {"V2", "V3", "V4", "V5", "V6"})
        self.assertTrue(any(not c["expected"]["approvable"] and not c["expected"]["failed"] for c in self.cases), "V7")


class AssistantContract(unittest.TestCase):
    def test_example_proposal_is_valid_and_passes(self):
        example = json.loads((ASSISTANT / "examples" / "proposal.cohort-fix.json").read_text())
        Draft202012Validator(proposal_schema()).validate(example)
        v = verify(example, Facts("TEMPLATE_PARAM_MISSING", 212, {"appointmentTime"}))
        self.assertTrue(v.approvable)
        prompt = ASSISTANT / f"prompt-{example['model']['promptVersion']}.md"
        self.assertTrue(prompt.exists(), "the proposal names a prompt version that exists")

    def test_tools_are_valid_schemas_and_return_no_values(self):
        tools = json.loads((ASSISTANT / "tools.json").read_text())["tools"]
        self.assertEqual({t["name"] for t in tools},
                         {"get_dlq_summary", "get_template", "list_recent_results", "get_schema_changes"})
        for t in tools:
            with self.subTest(tool=t["name"]):
                Draft202012Validator.check_schema(t["input_schema"])
                Draft202012Validator.check_schema(t["output_schema"])
                out = json.dumps(t["output_schema"])
                names = re.findall(r'"([A-Za-z]+)":\s*\{', out)
                self.assertFalse([n for n in names if VALUE_BEARING.search(n)], "no value-bearing field")


if __name__ == "__main__":
    unittest.main()
