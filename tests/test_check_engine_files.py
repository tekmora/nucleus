# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""The hook files must be the ones the pinned praetor engine writes.

The plan lines are the ones praetorctl printed for a clean tree and for planted edits.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_engine_files.py"
GUARD = ".config/agent/hooks/block_evasion.py"
LAUNCHER = ".config/lefthook/engine.sh"
TREE = ".config/lefthook/scripts/checkpoint_tree.py"
CLEAN = {
    LAUNCHER: "Existing hook engine launcher verified present",
    ".config/lefthook/python.sh": "Existing shared checkpoint evaluator preserved",
    ".config/lefthook/scripts/common.py": "Existing shared checkpoint evaluator preserved",
    ".config/lefthook/scripts/checkpoint.py": "Existing shared checkpoint evaluator preserved",
    TREE: "Existing shared checkpoint evaluator preserved",
    ".config/agent/checkpoint.json": "Existing checkpoint policy preserved",
    GUARD: "Existing agent anti-evasion interceptor verified present",
}
DIFFERS = (
    "Existing file differs from the scaffold adoption writes (-1/+0 lines); not audit-verified; "
    "kept, --force included (delete it and re-run adopt to regenerate it)"
)
REFRESHED = "Refreshed an unedited earlier Praetor hook engine launcher to the current text"


def plan(changes: dict[str, str | None] | None = None, extra: str = "") -> str:
    """Render a plan, with some lines replaced or, for None, left out."""
    lines = {**CLEAN, **(changes or {})}
    body = [f"  ~ [PLAN]  {path:<38} : {text}" for path, text in lines.items() if text]
    return "\n".join([*body, extra, ""])


def check(tmp_path: Path, output: str, status: int = 0) -> subprocess.CompletedProcess[str]:
    """Run the script against an engine stub that prints output."""
    (tmp_path / "plan.txt").write_text(output, encoding="utf-8")
    stub = tmp_path / "praetorctl"
    stub.write_text(
        f'#!/bin/sh\ncat "{tmp_path / "plan.txt"}"\nexit {status}\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return run(tmp_path, str(stub))


def run(source: Path, praetorctl: str) -> subprocess.CompletedProcess[str]:
    """Run the script with one engine and one praetor checkout."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--praetorctl", praetorctl, "--source", str(source)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_unchanged_files_pass(tmp_path):
    result = check(tmp_path, plan())
    assert result.returncode == 0, result.stderr


def test_a_change_outside_the_hook_folders_passes(tmp_path):
    other = f"  ~ [PLAN]  CONTRIBUTING.md                        : {DIFFERS}"
    assert check(tmp_path, plan(extra=other)).returncode == 0


@pytest.mark.parametrize(
    ("path", "text"),
    [(GUARD, DIFFERS), (LAUNCHER, REFRESHED), (TREE, "Existing file replaced")],
)
def test_a_changed_file_is_refused_by_name(tmp_path, path, text):
    result = check(tmp_path, plan({path: text}))
    assert result.returncode == 1
    assert path in result.stderr


def test_an_edited_checkpoint_script_is_refused(tmp_path):
    """The engine then drops the per-script lines and prints one summary."""
    dropped = dict.fromkeys(path for path in CLEAN if "/scripts/" in path)
    summary = (
        f"  ! Kept the checkpoint scripts together. These differ from the verified source: {TREE}."
    )
    result = check(tmp_path, plan(dropped, summary))
    assert result.returncode == 1
    assert TREE in result.stderr


def test_a_file_the_engine_would_create_is_refused(tmp_path):
    line = "  + [PLAN]  .config/lefthook/scripts/new.py        : Shared checkpoint evaluator"
    result = check(tmp_path, plan(extra=line))
    assert result.returncode == 1
    assert "new.py" in result.stderr


@pytest.mark.parametrize("output", ["", "nothing to do\n"])
def test_a_plan_without_the_hook_files_is_refused(tmp_path, output):
    result = check(tmp_path, output)
    assert result.returncode == 1
    assert GUARD in result.stderr


def test_a_failing_engine_is_refused(tmp_path):
    result = check(tmp_path, plan(), status=3)
    assert result.returncode == 1
    assert "exited 3" in result.stderr


def test_a_missing_engine_or_checkout_is_refused(tmp_path):
    assert run(tmp_path, str(tmp_path / "absent")).returncode == 1
    assert "no praetor checkout" in run(tmp_path / "absent", "praetorctl").stderr


def test_ci_moves_the_pinned_source_out_before_checking_the_files():
    """adopt refuses a repository that holds another checkout, so the source must leave first."""
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    jobs = [
        [step.get("run", "") for step in job.get("steps", [])] for job in workflow["jobs"].values()
    ]
    move = 'mv praetor-src "${RUNNER_TEMP}/praetor-src"'
    runs = next(steps for steps in jobs if move in steps)
    call = 'python3 scripts/check_engine_files.py --source "${RUNNER_TEMP}/praetor-src"'
    assert runs.index(move) < runs.index(call)
    assert not [step for step in runs[runs.index(call) :] if " praetor-src" in step]
    assert runs.index(call) > next(i for i, step in enumerate(runs) if "go build" in step)
