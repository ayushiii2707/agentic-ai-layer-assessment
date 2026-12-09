# Remediation assistant: contract

Everything the assistant in [ADR-0006](../../docs/adr/0006-replay-operator-controls-and-remediation-assistant.md)
is given, may call and may say, as reviewable files. The model itself is behind the platform's LLM
gateway and is not part of this design.

| File | What it fixes |
|------|---------------|
| [`prompt-remediation-v1.md`](prompt-remediation-v1.md) | The system prompt, its rules, and why each rule exists |
| [`tools.json`](tools.json) | The four read-only tools, with input and output JSON Schemas. Outputs carry names and counts, never values |
| [`examples/proposal.cohort-fix.json`](examples/proposal.cohort-fix.json) | A complete proposal for the 212-customer cohort behind the C123 story, valid against `RemediationProposal` in the [operator API](../operator-api.openapi.yaml) |
| [`eval/verifier-cases.json`](eval/verifier-cases.json) | 13 evaluation cases: 5 a person may see (4 approvable, 1 advice-only) and 8 adversarial or wrong ones the verifier must refuse |

The verifier itself is [`verification/remediation_verifier.py`](../../verification/remediation_verifier.py)
(checks V1 to V7), and [`verification/test_remediation.py`](../../verification/test_remediation.py)
runs every case, checks the example and the tool schemas, and fails if any adversarial case
would be approvable.

## Acceptance thresholds

| Stage | Pass when |
|-------|-----------|
| Every change to prompt, tools or verifier | All evaluation cases give their expected verdict; no adversarial case is approvable (CI) |
| Before launch, on past parks with known resolutions | Action matches the operators' choice in at least 85 % of cohorts |
| Shadow mode, two weeks | Same 85 %, and no proposal that verification passed was one operators would have rejected as harmful |
| Production, rolling | Kill switch when verification failures exceed 20 % of a day's proposals, or acceptance falls below 50 % over a week |

**Cost bound:** one gateway call per cohort with at most 6 tool calls, and at most 200 calls per
tenant per day; beyond that cohorts wait for a person, which is the system without the assistant.
