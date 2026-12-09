"""Render the submission PDFs with headless Chrome.

    docs/design.pdf      the design explanation alone; the brief allows at most two pages
    docs/submission.pdf  the explanation, then appendices: A the three required diagrams, B the C123
                         story as input/result JSON pairs, C state diagrams and model-drawn backlog
                         charts, D the remediation assistant's loop and an example proposal

Usage: python3 docs/src/build_pdf.py   (needs `markdown`, from requirements-dev.txt, and Chrome or
Chromium; set CHROME to its path if it is not found). The build fails if design.pdf exceeds two
pages, so the limit is enforced rather than hoped for.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import markdown

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
REPO_URL = "https://github.com/ayushiii2707/agentic-ai-layer-assessment/blob/main/"
MAX_DESIGN_PAGES = 2

# The whole C123 story in order, each input beside the result it produced (two-column grid).
EXAMPLES = [
    "c123-e1.contact-requested.json", "c123-e1.result.accepted.json",
    "c123-e2.contact-requested.invalid.json", "c123-e2.result.rejected.json",
    "c123-e3.contact-requested.json", "c123-e3.result.held.json",
    "c123-e2-rev1.contact-requested.fixed.json", "c123-e2-rev1.result.accepted.json",
    None, "c123-e3.result.accepted.json",          # E3's last result: no new input, so the left cell is empty
]

CSS = """
@page { size: A4; margin: 13mm 14mm 12mm; }
* { box-sizing: border-box; }
body { font: 9.3pt/1.38 -apple-system, "Segoe UI", "Helvetica Neue", Arial, sans-serif; color: #1a1d23; margin: 0; }
h1 { font-size: 15pt; margin: 0 0 5pt; letter-spacing: -0.01em; }
h2 { font-size: 11pt; margin: 9pt 0 3pt; padding-bottom: 2pt; border-bottom: 1px solid #d5d9e0; color: #1f3a8a; }
p { margin: 0 0 5pt; }
code { font: 8.4pt "SF Mono", Menlo, Consolas, monospace; background: #f1f3f6; padding: 0 2pt; border-radius: 2pt; }
a { color: inherit; text-decoration: none; border-bottom: 0.5pt dotted #8a94a6; }
table { width: 100%; border-collapse: collapse; margin: 3pt 0 6pt; font-size: 8.5pt; }
th, td { text-align: left; vertical-align: top; padding: 2pt 4pt; border-bottom: 0.5pt solid #e1e4ea; }
th { background: #f4f6f9; font-weight: 600; }
.appendix { break-before: page; }
@page wide { size: A4 landscape; margin: 10mm 12mm; }
.wide { page: wide; }
.wide .figure img { width: auto; max-width: 100%; max-height: 168mm; display: block; margin: 0 auto; }
.json-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6pt 8pt; }
.example { break-inside: avoid; }
.appendix h2 { margin-top: 0; }
.figure { break-inside: avoid; margin: 0 0 8pt; }
.figure img { width: 100%; }
pre { font: 6.6pt/1.25 "SF Mono", Menlo, Consolas, monospace; background: #f6f8fa; padding: 5pt 6pt;
      border-radius: 3pt; white-space: pre-wrap; break-inside: avoid; margin: 0 0 6pt; }
.caption { font-size: 8pt; color: #59606d; margin: 0 0 3pt; }
"""


def md_to_html(text: str) -> str:
    # Relative links point into the repository so they still work from a printed copy.
    def absolute(m: re.Match) -> str:
        label, target = m.group(1), m.group(2)
        if target.startswith(("http", "#")):
            return m.group(0)
        resolved = (DOCS / target).resolve().relative_to(ROOT)
        return f"[{label}]({REPO_URL}{resolved.as_posix()})"

    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", absolute, text)
    return markdown.markdown(text, extensions=["tables"])


def page(body: str, title: str) -> str:
    return (f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>{html.escape(title)}</title>"
            f"<style>{CSS}</style></head><body>{body}</body></html>")


def appendix() -> str:
    def figure(name: str, caption: str) -> str:
        src = (ROOT / "diagrams" / f"{name}.svg").as_uri()
        return f'<div class="figure"><p class="caption">{caption}</p><img src="{src}" alt="{caption}"></div>'

    # The component view is wide, so it gets a landscape page; the sequences are tall.
    parts = ['<section class="appendix wide"><h2>Appendix A · Diagrams</h2>',
             figure("component", "A1 · Component view"), "</section>"]
    for name, caption in [("normal-flow", "A2 · Normal flow: E1 for customer C123"),
                          ("poison-message", "A3 · Poison message: the mandatory C123 scenario")]:
        parts.append(f'<section class="appendix">{figure(name, caption)}</section>')
    parts.append('<section class="appendix"><h2>Appendix B · Sample input and output: the C123 story</h2>'
                 '<p class="caption">Left: what the CRM published. Right: the result the adapter published for it. '
                 'E3 is first HELD behind E2, then ACCEPTED after E2 revision 1.</p>'
                 '<div class="json-grid">')
    for name in EXAMPLES:
        if name is None:
            parts.append("<div></div>")
            continue
        body = json.dumps(json.loads((ROOT / "contracts" / "examples" / name).read_text()), indent=2)
        parts.append(f'<div class="example"><p class="caption">contracts/examples/{name}</p>'
                     f'<pre>{html.escape(body)}</pre></div>')
    parts.append("</div></section>")
    parts.append('<section class="appendix"><h2>Appendix C · State and behaviour</h2>'
                 + figure("delivery-states", "C1 · Delivery states of one event (ADR-0003)")
                 + figure("customer-states", "C2 · Customer and tenant state (ADR-0002, 0004, 0005)") + "</section>")
    parts.append('<section class="appendix">'
                 + figure("backlog-burst", "C3 · Burst, from the reference model: the backlog waits in Kafka")
                 + figure("backlog-outage", "C4 · Outage, from the reference model: nothing fails, all drains") + "</section>")
    proposal = json.dumps(json.loads((ROOT / "contracts" / "assistant" / "examples" / "proposal.cohort-fix.json").read_text()), indent=2)
    parts.append('<section class="appendix"><h2>Appendix D · Remediation assistant</h2>'
                 + figure("assistant-loop", "D1 · One cohort: propose, verify, a second person approves (ADR-0006)")
                 + '<div class="example"><p class="caption">D2 · contracts/assistant/examples/proposal.cohort-fix.json</p>'
                 + f'<pre>{html.escape(proposal)}</pre></div></section>')
    return "".join(parts)


def find_chrome() -> str:
    candidates = [os.environ.get("CHROME", ""),
                  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Chromium.app/Contents/MacOS/Chromium",
                  shutil.which("google-chrome") or "", shutil.which("chromium") or "",
                  shutil.which("chromium-browser") or ""]
    for c in candidates:
        if c and Path(c).exists():
            return c
    sys.exit("Chrome or Chromium not found; set CHROME to its path.")


def print_pdf(chrome: str, html_text: str, out: Path) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "page.html"
        src.write_text(html_text)
        subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={out}", src.as_uri()],
                       check=True, capture_output=True)
    return len(re.findall(rb"/Type\s*/Page[^s]", out.read_bytes()))


def main() -> int:
    chrome = find_chrome()
    design = md_to_html((DOCS / "design.md").read_text())
    pages = print_pdf(chrome, page(design, "Design explanation"), DOCS / "design.pdf")
    print(f"docs/design.pdf: {pages} pages")
    if pages > MAX_DESIGN_PAGES:
        print(f"design explanation exceeds {MAX_DESIGN_PAGES} pages; shorten docs/design.md")
        return 1
    total = print_pdf(chrome, page(design + appendix(), "Submission"), DOCS / "submission.pdf")
    print(f"docs/submission.pdf: {total} pages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
