#!/usr/bin/env python3
# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""Refuse hook files that differ from what the pinned praetor engine writes.

``praetorctl adopt`` owns the files below ``.config/agent/`` and ``.config/lefthook/``. It keeps an
edited copy and exits 0, so a pin can move while the hooks stay behind. This script reads the plan
of ``adopt --dry-run``, which writes nothing, and accepts only the lines that report a file as
unchanged. Any other line about those folders fails, and so does a plan that leaves out a file
this repository relies on.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

TIMEOUT_SECONDS = 120
OWNED = re.compile(r"\.config/(?:agent|lefthook)/[A-Za-z0-9_./-]*[A-Za-z0-9_]")
UNCHANGED = re.compile(
    r"^\s*~ \[PLAN\]\s+(?P<path>\S+)\s+: Existing [a-z -]+ (?:preserved|verified present)$"
)
REQUIRED = frozenset(
    {
        ".config/agent/checkpoint.json",
        ".config/agent/hooks/block_evasion.py",
        ".config/lefthook/engine.sh",
        ".config/lefthook/python.sh",
        ".config/lefthook/scripts/checkpoint.py",
        ".config/lefthook/scripts/common.py",
    }
)


def read_plan(praetorctl: str, source: str, root: str) -> str:
    """Return the adoption plan, or raise when the engine does not produce one."""
    command = [praetorctl, "adopt", "--path", root, "--lock-source-root", source, "--dry-run"]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"the adoption plan did not run: {exc}") from exc
    output = result.stdout + result.stderr
    if result.returncode != 0:
        raise RuntimeError(f"the adoption plan exited {result.returncode}:\n{output.strip()}")
    return output


def find_problems(plan: str) -> list[str]:
    """List each plan line that reports a change, and each required file the plan leaves out."""
    problems = []
    unchanged = set()
    for line in plan.splitlines():
        if not OWNED.search(line):
            continue
        match = UNCHANGED.match(line)
        if match:
            unchanged.add(match["path"])
        else:
            problems.append(line.strip())
    problems.extend(f"{path}: not reported as unchanged" for path in sorted(REQUIRED - unchanged))
    return problems


def main(argv: list[str] | None = None) -> int:
    """Compare the hook files with the plan of the pinned engine."""
    parser = argparse.ArgumentParser(description="Compare the hook files with the pinned engine.")
    parser.add_argument("--praetorctl", default="praetorctl", help="engine built at the pin")
    parser.add_argument("--source", required=True, help="praetor checkout at the pin")
    parser.add_argument("--root", default=".", help="repository to check")
    args = parser.parse_args(argv)
    if not Path(args.source).is_dir():
        print(f"ERROR: no praetor checkout at {args.source}", file=sys.stderr)
        return 1
    try:
        problems = find_problems(read_plan(args.praetorctl, args.source, args.root))
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    if problems:
        print("ERROR: hook files differ from the pinned engine:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        print(
            "Regenerate them as docs/repository-governance.md describes under 'Moving the pin'.",
            file=sys.stderr,
        )
        return 1
    print("Hook files match the pinned engine.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
