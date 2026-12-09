"""Backlog charts drawn from the reference model, not by hand.

    python3 diagrams/src/charts.py          write backlog-burst.svg and backlog-outage.svg
    python3 diagrams/src/charts.py --check  fail if either differs from a fresh run

Each chart re-runs a verification scenario (same parameters as the test) with a fixed seed, so
the picture is exactly what the model does. It shows the point of back-pressure: the backlog
waits in Kafka, while worker memory stays under its cap.
"""
from __future__ import annotations

import sys
from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(OUT.parent / "verification"))

from adapter_model import Config, Sim, event  # noqa: E402

W, H = 920, 380
L, R, T, B = 78, 24, 78, 52          # plot margins


def background(n, start_ms, rate_per_s, tenants=20, prefix="B"):
    step = 1000 / rate_per_s
    return [event(f"{prefix}{i}", f"T-{i % tenants:03d}", f"{prefix}-cust-{i}", 1, start_ms + int(i * step))
            for i in range(n)]


def burst():
    s = Sim(Config())
    s.publish(background(360_000, 0, 3_000))
    s.run(400_000, sample_every_ms=2_000)
    return s, (0, 120), "3,000/s burst for 120 s"


def outage():
    s = Sim(Config())
    s.provider.outages.append((5_000, 125_000))
    s.publish(background(60_000, 0, 400))
    s.run(600_000, sample_every_ms=2_000)
    return s, (5, 125), "provider down"


def nice(v):
    """Smallest round gridline step that fits v in five steps."""
    for mag in (1_000, 10_000, 100_000, 1_000_000):
        for step in (1, 2, 2.5, 5):
            if v <= 5 * step * mag:
                return step * mag
    return v / 5


def chart(title, subtitle, sim, window, window_label):
    pts = sim.series
    cap = 2 * sim.cfg.partitions * sim.cfg.buffer_cap
    t_max = pts[-1]["t_s"]
    y_step = nice(max(max(p["lag"] for p in pts), cap) * 1.1)
    y_max = y_step * 5
    pw, ph = W - L - R, H - T - B
    x = lambda t: L + pw * t / t_max
    y = lambda v: T + ph * (1 - v / y_max)
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
         f'font-family="system-ui, -apple-system, Segoe UI, sans-serif">',
         f"<title>{escape(title)}</title>",
         f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
         f'<text x="24" y="32" font-size="18" font-weight="700" fill="#14171f">{escape(title)}</text>',
         f'<text x="24" y="52" font-size="12" fill="#5b6270">{escape(subtitle)}</text>']
    w0, w1 = window
    o.append(f'<rect x="{x(w0):.1f}" y="{T}" width="{x(w1) - x(w0):.1f}" height="{ph}" fill="#fff3e3"/>')
    o.append(f'<text x="{(x(w0) + x(w1)) / 2:.1f}" y="{T + 16}" text-anchor="middle" font-size="11" '
             f'fill="#9a5a12">{escape(window_label)}</text>')
    for i in range(6):
        v = y_step * i
        o.append(f'<line x1="{L}" y1="{y(v):.1f}" x2="{W - R}" y2="{y(v):.1f}" stroke="#e6e8ec"/>')
        o.append(f'<text x="{L - 8}" y="{y(v) + 4:.1f}" text-anchor="end" font-size="11" fill="#5b6270">{v:,.0f}</text>')
    t_step = 60 if t_max > 240 else 30
    t = 0
    while t <= t_max:
        o.append(f'<text x="{x(t):.1f}" y="{H - B + 18}" text-anchor="middle" font-size="11" fill="#5b6270">{t:.0f} s</text>')
        t += t_step
    o.append(f'<line x1="{L}" y1="{y(cap):.1f}" x2="{W - R}" y2="{y(cap):.1f}" stroke="#c43c3c" stroke-dasharray="6 4"/>')
    o.append(f'<text x="{L + 8}" y="{y(cap) - 6:.1f}" font-size="11" fill="#c43c3c">'
             f'memory cap: {cap:,} buffered events across all workers</text>')
    for key, colour, label in (("lag", "#3b6fd8", "consumer lag: not yet completed"),
                               ("in_memory", "#d9822b", "of which buffered in memory")):
        path = " ".join(f"{x(p['t_s']):.1f},{y(p[key]):.1f}" for p in pts)
        o.append(f'<polyline points="{path}" fill="none" stroke="{colour}" stroke-width="2.2"/>')
    peak = max(pts, key=lambda p: p["lag"])
    o.append(f'<circle cx="{x(peak["t_s"]):.1f}" cy="{y(peak["lag"]):.1f}" r="4" fill="#3b6fd8"/>')
    o.append(f'<text x="{x(peak["t_s"]) + 8:.1f}" y="{y(peak["lag"]) - 6:.1f}" font-size="11" fill="#13306b">'
             f'peak {peak["lag"]:,} at {peak["t_s"]:.0f} s</text>')
    lx = L + 8
    for colour, label in (("#3b6fd8", "consumer lag: not yet completed"), ("#d9822b", "of which buffered in memory")):
        o.append(f'<rect x="{lx}" y="{H - 18}" width="14" height="4" fill="{colour}"/>')
        o.append(f'<text x="{lx + 20}" y="{H - 13}" font-size="11.5" fill="#2b2f38">{label}</text>')
        lx += 220
    o.append(f'<text x="{(L + W - R) / 2 + 120:.0f}" y="{T + 36}" font-size="11" fill="#13306b">'
             'the gap between the lines waits in Kafka</text>')
    o.append(f'<text x="{W - R}" y="{H - 13}" text-anchor="end" font-size="11" fill="#5b6270">'
             f'drained at {t_max:.0f} s · 429s: {sim.provider.http_429} · seed 7</text>')
    o.append("</svg>")
    return "\n".join(o) + "\n"


def render_all() -> dict[str, str]:
    s, win, label = burst()
    files = {"backlog-burst.svg": chart(
        "Burst: the backlog waits in Kafka, not in memory",
        "Reference model, Burst scenario: 360,000 events at 3,000/s over 20 tenants, provider limit 100 req/s each",
        s, win, label)}
    s, win, label = outage()
    files["backlog-outage.svg"] = chart(
        "Outage: nothing fails, everything drains after recovery",
        "Reference model, Outage scenario: 400 events/s, provider down for 120 s (30 min in production)",
        s, win, label)
    return files


def main(argv):
    files = render_all()
    if "--check" in argv:
        stale = [n for n, c in files.items() if not (OUT / n).exists() or (OUT / n).read_text() != c]
        print("out of date: " + ", ".join(stale) if stale else "charts up to date")
        return 1 if stale else 0
    for name, content in files.items():
        (OUT / name).write_text(content)
        print("wrote", name)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
