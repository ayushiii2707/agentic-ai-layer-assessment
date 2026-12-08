"""Contract tests: schemas, examples, AsyncAPI and OpenAPI documents stay consistent."""
from __future__ import annotations

import copy
import json
import unittest
import uuid
from pathlib import Path

import yaml
from jsonschema import Draft7Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ROOT / "schemas"
EXAMPLES = ROOT / "examples"

# Namespace for deterministic result ids: UUIDv5(NS, f"{eventId}:{status}:{revision}").
RESULT_ID_NAMESPACE = uuid.UUID("6f1c2e7a-3b4d-5e6f-8a9b-0c1d2e3f4a5b")

# Minimal template-registry fixture for the semantic layer (the schema cannot know
# which parameters a template requires).
TEMPLATE_REQUIRED_PARAMS = {("tmpl_appt_reminder", 3): {"firstName", "appointmentTime", "clinicName"}}


def load(path: Path):
    text = path.read_text()
    return yaml.safe_load(text) if path.suffix in {".yaml", ".yml"} else json.loads(text)


def validator(name: str) -> Draft7Validator:
    schema = load(SCHEMAS / name)
    Draft7Validator.check_schema(schema)
    return Draft7Validator(schema, format_checker=FormatChecker())


REQUEST = validator("contact-requested.v1.schema.json")
RESULT = validator("delivery-result.v1.schema.json")


def request_examples():
    return sorted(EXAMPLES.glob("*.contact-requested*.json"))


def result_examples():
    return sorted(EXAMPLES.glob("*.result.*.json"))


def errors(v: Draft7Validator, doc) -> list[str]:
    return [f"{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in v.iter_errors(doc)]


def resolve_ref(doc, ref: str, base: Path):
    file_part, _, pointer = ref.partition("#")
    target = load((base / file_part).resolve()) if file_part else doc
    for token in filter(None, pointer.split("/")):
        target = target[token.replace("~1", "/").replace("~0", "~")]
    return target


def iter_refs(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "$ref" and isinstance(v, str):
                yield v
            else:
                yield from iter_refs(v)
    elif isinstance(node, list):
        for item in node:
            yield from iter_refs(item)


class SchemaExamples(unittest.TestCase):
    def test_every_request_example_is_schema_valid(self):
        self.assertTrue(request_examples())
        for path in request_examples():
            with self.subTest(example=path.name):
                self.assertEqual(errors(REQUEST, load(path)), [])

    def test_every_result_example_is_schema_valid(self):
        self.assertTrue(result_examples())
        for path in result_examples():
            with self.subTest(example=path.name):
                self.assertEqual(errors(RESULT, load(path)), [])

    def test_poison_event_is_schema_valid_but_semantically_invalid(self):
        """E2 passes the schema: the failure is deterministic and semantic, so it must park, not retry."""
        e2 = load(EXAMPLES / "c123-e2.contact-requested.invalid.json")
        self.assertEqual(errors(REQUEST, e2), [])
        data = e2["data"]
        missing = TEMPLATE_REQUIRED_PARAMS[(data["templateId"], data["templateVersion"])] - set(data["parameters"])
        self.assertEqual(missing, {"appointmentTime"})
        rejected = load(EXAMPLES / "c123-e2.result.rejected.json")["data"]["reason"]
        self.assertEqual(rejected["fields"], ["data.parameters.appointmentTime"])
        self.assertFalse(rejected["retryable"])

    def test_c123_story_is_consistent(self):
        e = {n: load(EXAMPLES / f"c123-{n}.contact-requested{s}.json")
             for n, s in [("e1", ""), ("e2", ".invalid"), ("e3", "")]}
        seqs = [int(e[n]["sequence"]) for n in ("e1", "e2", "e3")]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len({x["partitionkey"] for x in e.values()}), 1, "one customer, one partition key")
        held = load(EXAMPLES / "c123-e3.result.held.json")
        self.assertEqual(held["data"]["blockedBy"], e["e2"]["id"])
        fixed = load(EXAMPLES / "c123-e2-rev1.contact-requested.fixed.json")
        self.assertEqual((fixed["id"], fixed["sequence"]), (e["e2"]["id"], e["e2"]["sequence"]))
        self.assertEqual(fixed["data"]["revision"], 1)
        e2_ok = load(EXAMPLES / "c123-e2-rev1.result.accepted.json")["time"]
        e3_ok = load(EXAMPLES / "c123-e3.result.accepted.json")["time"]
        self.assertLess(e2_ok, e3_ok, "after the fix, E2' is accepted before E3")


class ResultSemantics(unittest.TestCase):
    def test_result_ids_are_deterministic(self):
        for path in result_examples():
            doc = load(path)
            d = doc["data"]
            expected = uuid.uuid5(RESULT_ID_NAMESPACE, f"{d['eventId']}:{d['status']}:{d['revision']}")
            with self.subTest(example=path.name):
                self.assertEqual(doc["id"], str(expected))
                self.assertEqual(doc["causationid"], d["eventId"])

    def test_results_never_echo_parameter_values_or_contact_points(self):
        sensitive = set()
        for path in request_examples():
            data = load(path)["data"]
            sensitive |= {str(v) for v in data["parameters"].values()}
            sensitive.add(data["recipient"]["address"])
        for path in result_examples():
            text = path.read_text()
            for value in sensitive:
                with self.subTest(example=path.name, value=value):
                    self.assertNotIn(value, text)


class NegativeCases(unittest.TestCase):
    def setUp(self):
        self.e1 = load(EXAMPLES / "c123-e1.contact-requested.json")
        self.held = load(EXAMPLES / "c123-e3.result.held.json")
        self.accepted = load(EXAMPLES / "c123-e1.result.accepted.json")

    def mutate(self, doc, fn):
        doc = copy.deepcopy(doc)
        fn(doc)
        return doc

    def test_request_rejections(self):
        cases = {
            "missing id": lambda d: d.pop("id"),
            "unknown channel": lambda d: d["data"].update(channel="FAX"),
            "unpadded sequence": lambda d: d.update(sequence="42"),
            "unknown top-level field": lambda d: d.update(foo="bar"),
            "major version 2 on v1 topic": lambda d: d.update(type="com.example.crm.contact.requested.v2"),
            "missing consent": lambda d: d["data"].pop("consent"),
            "missing purpose": lambda d: d["data"].pop("purpose"),
            "nested parameter object": lambda d: d["data"]["parameters"].update(x={"a": 1}),
        }
        for name, fn in cases.items():
            with self.subTest(case=name):
                self.assertTrue(errors(REQUEST, self.mutate(self.e1, fn)), name)

    def test_result_rejections(self):
        cases = {
            "HELD without blockedBy": (self.held, lambda d: d["data"].pop("blockedBy")),
            "HELD marked terminal": (self.held, lambda d: d["data"].update(terminal=True)),
            "ACCEPTED without provider": (self.accepted, lambda d: d["data"].pop("provider")),
            "ACCEPTED marked non-terminal": (self.accepted, lambda d: d["data"].update(terminal=False)),
            "REJECTED without reason": (self.accepted, lambda d: d["data"].update(status="REJECTED")),
        }
        for name, (base, fn) in cases.items():
            with self.subTest(case=name):
                self.assertTrue(errors(RESULT, self.mutate(base, fn)), name)


class ApiDocuments(unittest.TestCase):
    def assert_refs_resolve(self, path: Path):
        doc = load(path)
        refs = list(iter_refs(doc))
        self.assertTrue(refs)
        for ref in refs:
            with self.subTest(ref=ref):
                resolve_ref(doc, ref, path.parent)

    def test_asyncapi_refs_and_shape(self):
        path = ROOT / "asyncapi.yaml"
        self.assert_refs_resolve(path)
        doc = load(path)
        self.assertEqual(doc["asyncapi"], "3.0.0")
        for name, op in doc["operations"].items():
            with self.subTest(operation=name):
                self.assertIn(op["action"], {"send", "receive"})
                resolve_ref(doc, op["channel"]["$ref"], path.parent)
        for name, ch in doc["channels"].items():
            with self.subTest(channel=name):
                self.assertEqual(ch["address"], ch["bindings"]["kafka"]["topic"])

    def test_asyncapi_examples_validate_against_their_schemas(self):
        path = ROOT / "asyncapi.yaml"
        doc = load(path)
        for name, msg in doc["components"]["messages"].items():
            schema_ref = msg["payload"].get("schema", {}).get("$ref")
            if not schema_ref:
                continue
            v = Draft7Validator(resolve_ref(doc, schema_ref, path.parent), format_checker=FormatChecker())
            for example in msg.get("examples", []):
                with self.subTest(message=name, example=example["name"]):
                    self.assertEqual(errors(v, resolve_ref(doc, example["payload"]["$ref"], path.parent)), [])

    def test_openapi_refs_and_roles(self):
        path = ROOT / "operator-api.openapi.yaml"
        self.assert_refs_resolve(path)
        doc = load(path)
        self.assertTrue(doc["openapi"].startswith("3.1"))
        for route, ops in doc["paths"].items():
            for method, op in ops.items():
                with self.subTest(route=route, method=method):
                    self.assertIn("x-required-role", op, "every operation declares its RBAC role")
                    if method == "post":
                        names = {p.get("$ref", "") for p in op.get("parameters", [])}
                        self.assertIn("#/components/parameters/idempotencyKey", names)


if __name__ == "__main__":
    unittest.main()
