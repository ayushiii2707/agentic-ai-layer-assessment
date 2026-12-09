"""Tiny state-diagram renderer: one spec -> Mermaid `stateDiagram-v2` and a standalone SVG.

Same idea as seqdiag.py: one spec, two outputs that cannot drift. States are placed by hand on a
grid (a layout engine is not worth a dependency for three diagrams); transitions are straight
arrows clipped to the box edges, or a loop for a self-transition.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from html import escape

TONES = {   # fill, stroke, text
    "flow": ("#eef4ff", "#3b6fd8", "#13306b"),
    "ok": ("#e8f6ee", "#1f8a4c", "#0e4a28"),
    "bad": ("#fdecec", "#c43c3c", "#6b1414"),
    "park": ("#fff3e3", "#d9822b", "#6b3a07"),
    "end": ("#f1f2f4", "#7a8190", "#30343c"),
    "ops": ("#f3ecff", "#7c4ddb", "#3b1d7a"),
}
W, H = 150, 44


@dataclass(frozen=True)
class State:
    id: str
    label: str
    x: int
    y: int
    tone: str = "flow"
    note: str = ""
    terminal: bool = False


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    label: str
    at: float = 0.5          # where along the arrow the label sits
    tone: str = "flow"
    dy: int = 0              # lift the label off a horizontal arrow


@dataclass(frozen=True)
class StateDiagram:
    title: str
    subtitle: str
    width: int
    height: int
    states: tuple[State, ...]
    edges: tuple[Edge, ...]
    bands: tuple[tuple[str, int, int], ...] = ()      # (label, y0, y1)


def to_mermaid(d: StateDiagram) -> str:
    out = ["---", f"title: {d.title}", "---", "stateDiagram-v2", "    direction LR"]
    for s in d.states:
        label = s.label + (f" ({s.note})" if s.note else "")
        out.append(f'    state "{label}" as {s.id}')
    for e in d.edges:
        out.append(f"    {e.src} --> {e.dst} : {e.label}")
    for s in d.states:
        if s.terminal:
            out.append(f"    {s.id} --> [*]")
    return "\n".join(out) + "\n"


def _clip(cx, cy, tx, ty):
    """Point where the segment from a box centre towards (tx, ty) leaves the box."""
    dx, dy = tx - cx, ty - cy
    if dx == dy == 0:
        return cx, cy
    sx = (W / 2) / abs(dx) if dx else math.inf
    sy = (H / 2) / abs(dy) if dy else math.inf
    k = min(sx, sy)
    return cx + dx * k, cy + dy * k


def to_svg(d: StateDiagram) -> str:
    pos = {s.id: s for s in d.states}
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {d.width} {d.height}" '
         f'width="{d.width}" height="{d.height}" font-family="system-ui, -apple-system, Segoe UI, sans-serif">',
         f"<title>{escape(d.title)}</title>",
         "<defs>"]
    for tone, (_, stroke, _) in TONES.items():
        o.append(f'<marker id="a-{tone}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" '
                 f'markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{stroke}"/></marker>')
    o.append("</defs>")
    o.append(f'<rect width="{d.width}" height="{d.height}" fill="#ffffff"/>')
    o.append(f'<text x="24" y="34" font-size="20" font-weight="700" fill="#14171f">{escape(d.title)}</text>')
    o.append(f'<text x="24" y="56" font-size="12.5" fill="#5b6270">{escape(d.subtitle)}</text>')
    for label, y0, y1 in d.bands:
        o.append(f'<rect x="12" y="{y0}" width="{d.width - 24}" height="{y1 - y0}" rx="10" fill="none" '
                 f'stroke="#c9ced8" stroke-dasharray="5 4"/>')
        o.append(f'<text x="24" y="{y0 + 18}" font-size="11" font-weight="700" letter-spacing="0.06em" '
                 f'fill="#6b7280">{escape(label.upper())}</text>')
    labels = []
    for e in d.edges:
        stroke = TONES[e.tone][1]
        a, b = pos[e.src], pos[e.dst]
        if e.src == e.dst:
            x0, y0 = a.x + W / 2 - 30, a.y - H / 2
            o.append(f'<path d="M{x0},{y0} C{x0 + 10},{y0 - 46} {x0 + 60},{y0 - 46} {x0 + 30},{y0 + 2}" '
                     f'fill="none" stroke="{stroke}" stroke-width="1.6" marker-end="url(#a-{e.tone})"/>')
            if e.dy:                                   # above the loop, when there is room
                labels.append((x0 + 15, y0 - 44 + e.dy, e.label))
            else:                                      # beside it otherwise
                labels.append((x0 + 62 + 3.05 * len(e.label), y0 - 22, e.label))
            continue
        x1, y1 = _clip(a.x, a.y, b.x, b.y)
        x2, y2 = _clip(b.x, b.y, a.x, a.y)
        if any(f.src == e.dst and f.dst == e.src for f in d.edges):   # a pair both ways: side by side
            length = math.hypot(x2 - x1, y2 - y1)
            nx, ny = -(y2 - y1) / length * 7, (x2 - x1) / length * 7
            x1, y1, x2, y2 = x1 + nx, y1 + ny, x2 + nx, y2 + ny
        o.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{stroke}" '
                 f'stroke-width="1.6" marker-end="url(#a-{e.tone})"/>')
        labels.append((x1 + (x2 - x1) * e.at, y1 + (y2 - y1) * e.at + e.dy, e.label))
    for s in d.states:
        fill, stroke, ink = TONES[s.tone]
        width = 2.6 if s.terminal else 1.4
        o.append(f'<rect x="{s.x - W / 2}" y="{s.y - H / 2}" width="{W}" height="{H}" rx="9" '
                 f'fill="{fill}" stroke="{stroke}" stroke-width="{width}"/>')
        ty = s.y + (-2 if s.note else 5)
        o.append(f'<text x="{s.x}" y="{ty}" text-anchor="middle" font-size="13.5" font-weight="700" '
                 f'fill="{ink}">{escape(s.label)}</text>')
        if s.note:
            o.append(f'<text x="{s.x}" y="{s.y + 13}" text-anchor="middle" font-size="10.5" '
                     f'fill="{ink}">{escape(s.note)}</text>')
    for x, y, text in labels:          # last, so no box or arrow covers a label
        w = 6.1 * len(text) + 10
        o.append(f'<rect x="{x - w / 2:.1f}" y="{y - 9:.1f}" width="{w:.1f}" height="16" rx="4" '
                 f'fill="#ffffff" fill-opacity="0.92"/>')
        o.append(f'<text x="{x:.1f}" y="{y + 3:.1f}" text-anchor="middle" font-size="10.5" '
                 f'fill="#2b2f38">{escape(text)}</text>')
    o.append("</svg>")
    return "\n".join(o) + "\n"
