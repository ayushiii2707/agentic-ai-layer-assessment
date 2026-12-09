"""Repository guardrails from agents/settings.json (AGENTS.md, section 3).

    python3 scripts/check_repo.py                    links, attribution text, design page count
    python3 scripts/check_repo.py --range A..B       ...and the commit messages in A..B, the branch
                                                     name's prefix, and no merge commits in A..B

Exits non-zero and lists every violation. Suites and diagram sync run separately (`make check`).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = json.loads((ROOT / "agents" / "settings.json").read_text())
TEXT_SUFFIXES = {".md", ".py", ".sh", ".json", ".yaml", ".yml", ".mmd", ".svg", ".txt", ".toml", ".cfg", ""}
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def tracked_files() -> list[Path]:
    return [ROOT / p for p in git("ls-files").splitlines() if (ROOT / p).is_file()]


def attribution_terms() -> list[str]:
    return [base64.b64decode(t).decode().lower() for t in SETTINGS["attributionTerms"]["base64"]]


def check_attribution(errors: list[str]) -> None:
    terms = attribution_terms()
    for path in tracked_files():
        if path.suffix not in TEXT_SUFFIXES and path.name not in {"Makefile"}:
            continue
        text = path.read_text(errors="ignore").lower()
        for term in terms:
            if term in text:
                errors.append(f"attribution text in {path.relative_to(ROOT)}")


def markdown_files() -> list[Path]:
    files = []
    for root in SETTINGS["markdownRoots"]:
        p = ROOT / root
        files += [p] if p.is_file() else sorted(p.rglob("*.md"))
    return files


def check_links(errors: list[str]) -> None:
    for md in markdown_files():
        for target in LINK.findall(md.read_text()):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            path = target.split("#", 1)[0]
            if path and not (md.parent / path).exists():
                errors.append(f"broken link in {md.relative_to(ROOT)}: {target}")


def check_design_pages(errors: list[str]) -> None:
    pdf = ROOT / "docs" / "design.pdf"
    if pdf.exists():
        pages = len(re.findall(rb"/Type\s*/Page[^s]", pdf.read_bytes()))
        if pages > SETTINGS["maxDesignPages"]:
            errors.append(f"docs/design.pdf has {pages} pages; the brief allows {SETTINGS['maxDesignPages']}")


def check_commits(rev_range: str, errors: list[str]) -> None:
    types = "|".join(SETTINGS["commitTypes"])
    subject_re = re.compile(rf"^({types})(\([a-z0-9-]+\))?: \S.*$")
    terms = attribution_terms()
    log = git("log", "--no-merges", "--format=%h%x00%s%x00%b%x1e", rev_range)
    for entry in filter(None, (e.strip() for e in log.split("\x1e"))):
        sha, subject, body = (entry.split("\x00") + ["", ""])[:3]
        if not subject_re.match(subject):
            errors.append(f"{sha}: subject is not conventional: {subject!r}")
        if len(subject) > SETTINGS["commitSubjectMaxLength"]:
            errors.append(f"{sha}: subject longer than {SETTINGS['commitSubjectMaxLength']} characters")
        kind = subject.split("(", 1)[0].split(":", 1)[0]
        if not body.strip() and kind not in SETTINGS["commitBodyRequiredExceptTypes"]:
            errors.append(f"{sha}: no body explaining why ({subject})")
        if any(t in (subject + body).lower() for t in terms):
            errors.append(f"{sha}: attribution text in the commit message")


def current_branch() -> str | None:
    """The branch under check: the pull request's head in CI, else the checked-out branch."""
    head = os.environ.get("GITHUB_HEAD_REF")
    if head:
        return head
    out = subprocess.run(["git", "symbolic-ref", "--short", "-q", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    return out.stdout.strip() or None          # detached, e.g. while check_commits.sh replays a branch


def check_branch(rev_range: str, errors: list[str]) -> None:
    branch = current_branch()
    if branch and branch not in SETTINGS["protectedBranches"]:
        if not branch.startswith(tuple(SETTINGS["branchPrefixes"])):
            errors.append(f"branch {branch!r} has none of the prefixes {SETTINGS['branchPrefixes']}")
    if SETTINGS["mergeStrategy"] == "fast-forward":
        merges = git("log", "--merges", "--format=%h %s", rev_range).splitlines()
        errors += [f"{m.split()[0]}: merge commit; {branch or 'this branch'} must reach main by fast-forward"
                   for m in merges]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--range", help="commit range whose messages to check, e.g. origin/main..HEAD")
    args = parser.parse_args()
    errors: list[str] = []
    check_attribution(errors)
    check_links(errors)
    check_design_pages(errors)
    if args.range:
        check_commits(args.range, errors)
        check_branch(args.range, errors)
    for e in errors:
        print("FAIL", e)
    print("repository checks: " + ("passed" if not errors else f"{len(errors)} problem(s)"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
