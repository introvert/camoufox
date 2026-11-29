#!/usr/bin/env python3
"""Compare two guard runs: the previous release against the candidate.

Every release is checked against the one before it on the same host, so a
guard that the host cannot pass (timing, driver pacing) fails on both and
drops out, and what is left is what the candidate changed:

    regressed  passed on the previous release, fails on the candidate
    fixed      failed on the previous release, passes on the candidate
    added      only the candidate ran it (a new guard)
    removed    only the previous release ran it

Run the guards with --evidence-dir once per binary (see docs/RELEASING.md),
then:

    python3 -m ci.compare_guard_runs <previous evidence dir> <candidate evidence dir> \
        [--waive patches/<guard>.py="reason"] [--markdown]

Exits 1 while a regression is neither fixed nor waived. A waiver needs a
reason, and the reason goes into the release notes: it is a claim that the
failure is the host's or the guard's, not the browser's, made after rerunning
the guard on its own on both binaries.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

PASS = "pass"


def load_tests(directory: Path) -> Dict[str, str]:
    """test id -> outcome across every gate file in an evidence directory.

    Later attempts (gate.attemptN.json) replace earlier ones, as load_all does,
    and a test that passed on any attempt counts as passed.
    """
    tests: Dict[str, str] = {}
    files = sorted(directory.glob("*.json"), key=lambda p: (p.name.split(".")[0], p.name))
    if not files:
        raise SystemExit(f"no evidence files in {directory}")
    for path in files:
        data = json.loads(path.read_text())
        for test_id, outcome in (data.get("tests") or {}).items():
            if tests.get(test_id) != PASS:
                tests[test_id] = outcome
    return tests


@dataclass
class Comparison:
    regressed: List[str] = field(default_factory=list)
    fixed: List[str] = field(default_factory=list)
    added: List[str] = field(default_factory=list)
    removed: List[str] = field(default_factory=list)
    still_failing: List[str] = field(default_factory=list)
    passed: int = 0
    total: int = 0


def compare(previous: Dict[str, str], candidate: Dict[str, str]) -> Comparison:
    c = Comparison(total=len(candidate))
    for test_id in sorted(set(previous) | set(candidate)):
        before, after = previous.get(test_id), candidate.get(test_id)
        if after == PASS:
            c.passed += 1
        if before is None:
            c.added.append(test_id)
        elif after is None:
            c.removed.append(test_id)
        elif before == PASS and after != PASS:
            c.regressed.append(test_id)
        elif before != PASS and after == PASS:
            c.fixed.append(test_id)
        elif before != PASS and after != PASS:
            c.still_failing.append(test_id)
    return c


def parse_waivers(items: List[str]) -> Dict[str, str]:
    waivers: Dict[str, str] = {}
    for item in items:
        name, sep, reason = item.partition("=")
        if not sep or not reason.strip():
            raise SystemExit(f"--waive needs a reason: {item!r} (use name=reason)")
        waivers[name.strip()] = reason.strip()
    return waivers


def render(c: Comparison, candidate: Dict[str, str], waivers: Dict[str, str], markdown: bool) -> str:
    lines: List[str] = []
    bullet = "- " if markdown else "  "
    code = (lambda s: f"`{s}`") if markdown else (lambda s: s)
    lines.append(f"{c.passed}/{c.total} guards pass on the candidate.")

    def section(title: str, ids: List[str], note=None) -> None:
        if not ids:
            return
        lines.append(f"{'**' if markdown else ''}{title} ({len(ids)}){'**' if markdown else ''}:")
        for test_id in ids:
            extra = note(test_id) if note else ""
            lines.append(f"{bullet}{code(test_id)}{extra}")

    section("Regressed", [t for t in c.regressed if t not in waivers])
    section("Regressed, waived", [t for t in c.regressed if t in waivers], lambda t: f": {waivers[t]}")
    section("Fixed", c.fixed)
    section("Fail on both", c.still_failing)
    section("New guards", c.added, lambda t: "" if candidate.get(t) == PASS else " (fails)")
    section("Removed guards", c.removed)
    if not (c.regressed or c.fixed or c.still_failing or c.added or c.removed):
        lines.append("No guard changed outcome.")
    return "\n".join(lines)


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("previous", type=Path, help="evidence dir of the previous release")
    parser.add_argument("candidate", type=Path, help="evidence dir of the candidate")
    parser.add_argument("--waive", action="append", default=[], metavar="ID=REASON",
                        help="accept a regression, with the reason the release notes give")
    parser.add_argument("--markdown", action="store_true", help="print for the release notes")
    args = parser.parse_args(argv)

    previous, candidate = load_tests(args.previous), load_tests(args.candidate)
    waivers = parse_waivers(args.waive)
    unknown = sorted(set(waivers) - set(previous) - set(candidate))
    if unknown:
        raise SystemExit(f"--waive names guards neither run has: {', '.join(unknown)}")
    c = compare(previous, candidate)
    print(render(c, candidate, waivers, args.markdown))
    blocking = [t for t in c.regressed if t not in waivers]
    new_failing = [t for t in c.added if candidate.get(t) != PASS]
    if blocking or new_failing:
        print(f"\nNOT RELEASABLE: {len(blocking)} regression(s), {len(new_failing)} new guard(s) failing",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
