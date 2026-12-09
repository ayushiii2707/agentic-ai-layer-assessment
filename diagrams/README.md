# Diagrams

The three diagrams the brief requires, and three state diagrams that make the rules in the ADRs
visible. Each has an SVG (for reading and for the PDF) and a Mermaid twin (`.mmd`) that GitHub
renders natively.

| Diagram | SVG | Mermaid |
|---------|-----|---------|
| Component view | [component.svg](component.svg) | [component.mmd](component.mmd) |
| Normal-flow sequence | [normal-flow.svg](normal-flow.svg) | [normal-flow.mmd](normal-flow.mmd) |
| Poison-message sequence (mandatory C123 scenario) | [poison-message.svg](poison-message.svg) | [poison-message.mmd](poison-message.mmd) |
| Delivery states of one event (ADR-0003) | [delivery-states.svg](delivery-states.svg) | [delivery-states.mmd](delivery-states.mmd) |
| Customer and tenant state (ADR-0002, 0004, 0005) | [customer-states.svg](customer-states.svg) | [customer-states.mmd](customer-states.mmd) |
| Remediation assistant loop (ADR-0006) | [assistant-loop.svg](assistant-loop.svg) | [assistant-loop.mmd](assistant-loop.mmd) |

Two charts are drawn from the reference model rather than by hand:
[backlog-burst.svg](backlog-burst.svg) and [backlog-outage.svg](backlog-outage.svg).

![Burst backlog](backlog-burst.svg)

![Outage backlog](backlog-outage.svg)

## Component view

![Component view](component.svg)

## Normal flow

![Normal-flow sequence](normal-flow.svg)

## Poison message: C123

![Poison-message sequence](poison-message.svg)

## Delivery states

![Delivery states](delivery-states.svg)

## Customer and tenant state

![Customer and tenant state](customer-states.svg)

## Remediation assistant

![Remediation assistant loop](assistant-loop.svg)

## Editing

- The sequence diagrams are generated from one spec, [`src/flows.py`](src/flows.py), by the small
  renderer in [`src/seqdiag.py`](src/seqdiag.py). Regenerate after editing with
  `python3 diagrams/src/flows.py`. The tests (`python3 -m unittest discover -s diagrams`) fail if a
  generated `.mmd` or `.svg` drifts from its spec.
- The state diagrams are generated the same way from [`src/states.py`](src/states.py) by
  [`src/statediag.py`](src/statediag.py), and share the same check. A test also fails if the
  delivery-state diagram misses any status in the result-event schema.
- The backlog charts come from [`src/charts.py`](src/charts.py), which re-runs the Burst and
  Outage scenarios with a fixed seed; a test fails if a chart differs from a fresh run.
- The component view is laid out by hand: edit `component.svg` and keep `component.mmd` in step.

**Colour key:**

| Colour | Meaning |
|--------|---------|
| blue | live delivery path |
| amber | park, defer or release |
| green | result path |
| grey | state, control or replies |
| violet | operator plane |
| red | failure response |
