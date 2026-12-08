# Diagrams

The three diagrams the brief requires. Each has an SVG (for reading and for the PDF) and a
Mermaid twin (`.mmd`) that GitHub renders natively.

| Diagram | SVG | Mermaid |
|---------|-----|---------|
| Component view | [component.svg](component.svg) | [component.mmd](component.mmd) |
| Normal-flow sequence | [normal-flow.svg](normal-flow.svg) | [normal-flow.mmd](normal-flow.mmd) |
| Poison-message sequence (mandatory C123 scenario) | [poison-message.svg](poison-message.svg) | [poison-message.mmd](poison-message.mmd) |

## Component view

![Component view](component.svg)

## Normal flow

![Normal-flow sequence](normal-flow.svg)

## Poison message: C123

![Poison-message sequence](poison-message.svg)

## Editing

- The sequence diagrams are generated from one spec, [`src/flows.py`](src/flows.py), by the small
  renderer in [`src/seqdiag.py`](src/seqdiag.py). Regenerate after editing with
  `python3 diagrams/src/flows.py`. The tests (`python3 -m unittest discover -s diagrams`) fail if a
  generated `.mmd` or `.svg` drifts from its spec.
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
