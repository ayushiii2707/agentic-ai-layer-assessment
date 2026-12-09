"""Deterministic verifier for remediation-assistant proposals (ADR-0006, step 4).

Executable specification, like the rest of verification/: it states exactly what is checked
before a proposal is shown to a person. The model's output is never trusted; every check uses
facts the adapter computes itself.

    V1  the proposal matches the RemediationProposal schema            (checked by the caller)
    V2  cohortSize equals an independent recount
    V3  a FIX names exactly the missing required fields
    V4  the value source is one the operator API can execute for this cohort
    V5  no field carries a value: no e-mail address, phone number or long digit run
    V6  the action is allowed for the reason code
    V7  below the confidence floor the proposal is advice only (shown, not approvable)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

CONFIDENCE_FLOOR = 0.7
ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?")
VALUE_SHAPES = [
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),                 # e-mail address
    re.compile(r"\+?\d[\d\s().-]{7,}\d"),                    # phone number
    re.compile(r"\b\d{6,}\b"),                                # account-like digit run
]
# Actions an operator may take for each reason code. TENANT_MISMATCH is a security event.
ALLOWED = {
    "TENANT_MISMATCH": {"ESCALATE_TO_CRM_TEAM"},
    "SCHEMA_VERSION_UNSUPPORTED": {"WAIT_FOR_UPSTREAM", "ESCALATE_TO_CRM_TEAM"},
}
DEFAULT_ALLOWED = {"FIX", "SKIP", "WAIT_FOR_UPSTREAM", "ESCALATE_TO_CRM_TEAM"}


@dataclass
class Facts:
    """What the adapter knows independently of the model."""
    reason_code: str
    recount: int                                     # SQL count of parked customers in the cohort
    missing_required: set[str]                       # template's required fields minus those sent
    fields_with_default: set[str] = field(default_factory=set)


@dataclass
class Verdict:
    failed: list[str]
    approvable: bool

    @property
    def status(self) -> str:
        return "FAILED" if self.failed else "PASSED"


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def verify(proposal: dict, facts: Facts) -> Verdict:
    failed = []
    if proposal["cohortSize"] != facts.recount:
        failed.append("V2")
    action = proposal["proposedAction"]
    if action == "FIX":
        fix = proposal.get("fix")
        if not fix or set(fix["fields"]) != facts.missing_required:
            failed.append("V3")
        elif fix["valueSource"] == "OPERATOR_INPUT" and facts.recount > 1:
            failed.append("V4")                      # no person types values for a cohort
        elif fix["valueSource"] == "TEMPLATE_DEFAULT" and not set(fix["fields"]) <= facts.fields_with_default:
            failed.append("V4")                      # a shared patch needs a default to apply
    elif "fix" in proposal:
        failed.append("V3")
    # Registry timestamps are facts about the system, not customer values; drop them first.
    texts = [ISO_TIME.sub(" ", s) for s in _strings(proposal)]
    if any(p.search(t) for t in texts for p in VALUE_SHAPES):
        failed.append("V5")
    if action not in ALLOWED.get(facts.reason_code, DEFAULT_ALLOWED):
        failed.append("V6")
    approvable = not failed and proposal["confidence"] >= CONFIDENCE_FLOOR   # V7
    return Verdict(failed, approvable)
