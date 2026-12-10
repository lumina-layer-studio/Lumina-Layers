"""Validate the mechanically checkable part of contribution metadata.

Presence and syntax are checked here; authors remain responsible for truthful
model identities, verification claims, and whether assistance was used.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess


def conventional_title(title: str) -> bool:
    return re.fullmatch(r"[a-z]+(?:\([^\r\n()]+\))?!?: [^\r\n]+", title) is not None


def check_metadata(title: str, body: str) -> list[str]:
    failures = []
    if not conventional_title(title):
        failures.append("Title must use Conventional Commits syntax.")
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    sections = {}
    for match in re.finditer(r"^##\s+([^\n]+)\n(.*?)(?=^##\s|\Z)", body, re.MULTILINE | re.DOTALL):
        sections[match.group(1).strip().lower()] = match.group(2).strip()
    for name in ("summary", "validation", "ai assistance"):
        if not sections.get(name):
            failures.append(f"Missing or empty {name} section.")
    assistance = sections.get("ai assistance", "")
    if assistance and assistance.casefold() != "none":
        labels = ("Models and tools", "What each model helped with", "How the output was checked")
        for label in labels:
            match = re.search(r"\*\*" + re.escape(label) + r":\*\*\s*(.*?)(?=\*\*[^\n]+:\*\*|\Z)", assistance, re.DOTALL)
            if not match or not match.group(1).strip():
                failures.append(f"AI assistance needs a value for {label}.")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("event", type=Path, nargs="?")
    parser.add_argument("--base")
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args()
    if not args.event and not args.base:
        parser.error("Supply an event or a base commit")
    failures = []
    if args.event:
        event = json.loads(args.event.read_text(encoding="utf-8"))
        pr = event["pull_request"]
        failures.extend(check_metadata(pr["title"], pr.get("body") or ""))
    if args.base:
        titles = subprocess.check_output(["git", "log", "--no-merges", "--format=%s", f"{args.base}..{args.head}"], text=True).splitlines()
        failures.extend(f"Nonconventional commit title: {title}" for title in titles if not conventional_title(title))
    for failure in failures:
        print(failure)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
