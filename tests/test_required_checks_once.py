"""Tests for the event-driven one-shot required-checks status evaluator (`--once`)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
GATE_SCRIPT = REPO_ROOT / "scripts" / "required_checks_gate.py"

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import required_checks_gate as gate  # noqa: E402

NOW = datetime(2026, 10, 22, 4, 0, 0, tzinfo=UTC)
NOW_ISO = "2026-10-22T04:00:00Z"
BOUND = 19800
AGGREGATOR_PATH = ".github/workflows/required-aggregator.yml"
EXCLUDED = frozenset({AGGREGATOR_PATH})
IGNORED = frozenset({"Evaluate required checks", "required-checks"})
ALLOW_SKIP = frozenset({"Semgrep SAST", "Trivy Filesystem CVE Scan", "verify-tool-release"})


def _check(
    name: str,
    conclusion: str | None = "success",
    status: str = "completed",
    run_id: int = 1,
    check_suite: int | None = None,
) -> dict:
    item = {"id": run_id, "name": name, "status": status, "conclusion": conclusion}
    if check_suite is not None:
        item["check_suite"] = check_suite
    return item


def _wf(
    name: str = "build-matrix",
    path: str = ".github/workflows/build-matrix.yml",
    status: str = "completed",
    conclusion: str | None = "success",
    created_at: str = "2026-10-22T03:00:00Z",
    run_id: int = 10,
    event: str = "push",
    check_suite_id: int | None = None,
) -> dict:
    item = {
        "id": run_id,
        "name": name,
        "path": path,
        "status": status,
        "conclusion": conclusion,
        "created_at": created_at,
        "run_attempt": 1,
        "event": event,
    }
    if check_suite_id is not None:
        item["check_suite_id"] = check_suite_id
    return item


def test_decide_positive_all_success_and_allowed_skips():
    checks = [
        _check("Lint & Pytest Quality Gates", "success", run_id=1),
        _check("Compile Kernel (mainstream / x86_64)", "success", run_id=2),
        _check("Semgrep SAST", "skipped", run_id=3),
    ]
    wfs = [_wf("ci", ".github/workflows/ci.yml"), _wf("build-matrix")]
    state, desc = gate.decide(
        checks, wfs, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "success"
    assert desc == "2 passed, 1 skipped, 0 review limits"


def test_decide_negative_planted_failing_build_check_run():
    checks = [
        _check("Lint & Pytest Quality Gates", "success", run_id=1),
        _check("Compile Kernel (mainstream / x86_64)", "failure", run_id=2),
    ]
    wfs = [_wf("ci", ".github/workflows/ci.yml"), _wf("build-matrix", conclusion="failure")]
    state, desc = gate.decide(
        checks, wfs, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert desc == "Compile Kernel (mainstream / x86_64): failure (+1 more)"


@pytest.mark.parametrize(
    ("check_name", "conclusion", "expected"),
    [
        ("Compile Kernel (lts / arm64)", "cancelled", "Compile Kernel (lts / arm64): cancelled"),
        ("Lint & Pytest Quality Gates", "skipped", "Lint & Pytest Quality Gates: skipped"),
    ],
)
def test_decide_negative_cancelled_and_disallowed_skip(check_name, conclusion, expected):
    checks = [_check("REUSE lint", "success", run_id=1), _check(check_name, conclusion, run_id=2)]
    state, desc = gate.decide(
        checks, [_wf()], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert desc == expected


def test_decide_negative_multiple_problems_summarises_count():
    checks = [
        _check("Alpha Check", "failure", run_id=1),
        _check("Beta Check", "cancelled", run_id=2),
        _check("Gamma Check", "timed_out", run_id=3),
    ]
    state, desc = gate.decide(
        checks, [_wf()], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert desc == "Alpha Check: failure (+2 more)"


@pytest.mark.parametrize("conclusion", ["startup_failure", "cancelled", "failure", "timed_out"])
def test_decide_negative_failed_workflow_run_without_failing_check_run(conclusion):
    """A workflow that failed before its jobs reported fails the status on its own."""
    wfs = [_wf("ci", ".github/workflows/ci.yml"), _wf("build-matrix", conclusion=conclusion)]
    state, desc = gate.decide(
        [_check("REUSE lint")], wfs, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert desc == f"build-matrix: {conclusion}"


@pytest.mark.parametrize("conclusion", ["skipped", "neutral"])
def test_decide_boundary_skipped_or_neutral_workflow_run_passes(conclusion):
    wfs = [_wf("ci", ".github/workflows/ci.yml"), _wf("build-matrix", conclusion=conclusion)]
    state, _ = gate.decide(
        [_check("REUSE lint")], wfs, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "success"


def test_decide_pending_workflow_run_younger_than_bound():
    wfs = [
        _wf("ci", ".github/workflows/ci.yml", status="completed"),
        _wf(
            "build-matrix", status="in_progress", conclusion=None, created_at="2026-10-22T02:00:00Z"
        ),
    ]
    state, desc = gate.decide(
        [_check("REUSE lint")], wfs, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "pending"
    assert desc == "waiting on 1: build-matrix"


def test_decide_boundary_exact_bound_is_pending_and_one_second_over_fails():
    # NOW is 04:00:00Z; 19800s (5h30m) earlier is 2026-10-21T22:30:00Z.
    at_bound = [_wf("build-matrix", status="in_progress", created_at="2026-10-21T22:30:00Z")]
    state_eq, desc_eq = gate.decide(
        [_check("REUSE lint")], at_bound, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW
    )
    assert state_eq == "pending"
    assert desc_eq == "waiting on 1: build-matrix"

    over_bound = [_wf("build-matrix", status="in_progress", created_at="2026-10-21T22:29:59Z")]
    state_gt, desc_gt = gate.decide(
        [_check("REUSE lint")], over_bound, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW
    )
    assert state_gt == "failure"
    assert desc_gt == f"deadline of {BOUND}s passed; still running: build-matrix"


def test_decide_never_finishing_build_fails_at_bound():
    stuck = [
        _wf("build-matrix", status="queued", conclusion=None, created_at="2026-10-21T20:00:00Z")
    ]
    state, desc = gate.decide(
        [_check("REUSE lint")], stuck, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert desc == "deadline of 19800s passed; still running: build-matrix"


def test_decide_excluded_workflow_path_and_superseded_workflow_run_ignored():
    wfs = [
        _wf(
            "Required Checks Aggregator",
            path=AGGREGATOR_PATH,
            status="in_progress",
            created_at="2026-10-21T10:00:00Z",
            run_id=99,
        ),
        _wf("ci", ".github/workflows/ci.yml", status="in_progress", run_id=10),
        _wf("ci", ".github/workflows/ci.yml", status="completed", run_id=11),
    ]
    state, desc = gate.decide(
        [_check("REUSE lint")], wfs, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "success"
    assert desc == "1 check runs passed"


@pytest.mark.parametrize(
    "name", ["List required check targets", "Evaluate required checks", "required-checks"]
)
@pytest.mark.parametrize("suite", [None, 42])
def test_unrelated_failure_cannot_hide_behind_aggregator_name(name, suite):
    aggregator = _wf("required-aggregator", AGGREGATOR_PATH, check_suite_id=51)
    checks = [
        _check("lint"),
        _check(name, "failure", run_id=2, check_suite=suite),
        _check(name, "success", run_id=3, check_suite=51),
    ]
    for check in checks:
        check["app"] = {"id": 15368}
    state, desc = gate.decide(
        checks, [aggregator], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED | {name}
    )
    assert state == "failure" and name in desc


@pytest.mark.parametrize("old", ["failure", "cancelled", None])
def test_ignored_success_settles_its_own_retry_without_verifying_the_commit(old):
    previous = _check("required-checks", old, run_id=1)
    if old is None:
        previous["status"] = "in_progress"
    retry = _check("required-checks", run_id=2)
    previous["app"] = retry["app"] = {"id": 123}
    for pair in ([previous, retry], [retry, previous]):
        assert gate.active_runs(pair, [], EXCLUDED, IGNORED) == []
        assert (
            gate.decide(pair, [], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED)[0]
            == "failure"
        )
        checks = [*pair, _check("verified")]
        assert (
            gate.decide(checks, [], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED)[0]
            == "success"
        )
        different = dict(retry, app={"id": 456})
        assert gate.active_runs([previous, different], [], EXCLUDED, IGNORED) == [previous]


def test_decide_ignored_check_names_and_self_are_excluded():
    checks = [
        _check("Evaluate required checks", None, status="in_progress", run_id=1, check_suite=51),
        _check("required-checks", "failure", status="completed", run_id=2, check_suite=51),
        _check("REUSE lint", "success", status="completed", run_id=3),
    ]
    state, desc = gate.decide(
        checks,
        [_wf("required-aggregator", AGGREGATOR_PATH, check_suite_id=51)],
        "required-checks",
        ALLOW_SKIP,
        EXCLUDED,
        BOUND,
        NOW,
        IGNORED,
    )
    assert state == "success"
    assert desc == "1 check runs passed"


def test_decide_no_other_check_run_is_failure():
    checks = [
        _check("Evaluate required checks", None, status="in_progress", run_id=1, check_suite=51),
        _check("required-checks", None, status="in_progress", run_id=2, check_suite=51),
    ]
    state, desc = gate.decide(
        checks,
        [_wf("required-aggregator", AGGREGATOR_PATH, check_suite_id=51)],
        "required-checks",
        ALLOW_SKIP,
        EXCLUDED,
        BOUND,
        NOW,
        IGNORED,
    )
    assert state == "failure"
    assert "no check run besides 'required-checks'" in desc


def test_decide_workflow_runs_completed_but_non_actions_check_pending():
    checks = [
        _check("REUSE lint", "success", status="completed", run_id=1),
        _check("external/cla", None, status="in_progress", run_id=2),
    ]
    state, desc = gate.decide(
        checks, [_wf()], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "pending"
    assert desc == "waiting on 1: external/cla"


def _write_gh_stub(
    tmp_path: Path,
    wf_lines: str,
    check_lines: str,
    statuses_lines: str,
    fail_fetch: bool,
) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (tmp_path / "wf.jsonl").write_text(wf_lines, encoding="utf-8")
    (tmp_path / "checks.jsonl").write_text(check_lines, encoding="utf-8")
    (tmp_path / "statuses.jsonl").write_text(statuses_lines, encoding="utf-8")
    stub = bin_dir / "gh"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"root = pathlib.Path({str(tmp_path)!r})\n"
        'with (root / "gh_calls.jsonl").open("a", encoding="utf-8") as fh:\n'
        "    fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "args = ' '.join(sys.argv[1:])\n"
        f"if {fail_fetch!r} and ('actions/runs' in args or 'check-runs' in args):\n"
        "    sys.stderr.write('simulated API outage\\n')\n"
        "    sys.exit(1)\n"
        "if '-X POST' in args:\n"
        "    if (root / 'fail-post').exists() and 'state=pending' not in args:\n"
        "        sys.exit(1)\n"
        "    print('{}')\n"
        "elif 'actions/runs' in args:\n"
        '    sys.stdout.write((root / "wf.jsonl").read_text(encoding="utf-8"))\n'
        "elif 'check-runs' in args:\n"
        '    sys.stdout.write((root / "checks.jsonl").read_text(encoding="utf-8"))\n'
        "elif '/statuses' in args:\n"
        '    sys.stdout.write((root / "statuses.jsonl").read_text(encoding="utf-8"))\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return bin_dir


def _run_once_with_stub(
    tmp_path: Path,
    *,
    wf_lines: str,
    check_lines: str,
    statuses_lines: str = "",
    fail_fetch: bool = False,
    extra_args: list[str] | None = None,
) -> tuple[subprocess.CompletedProcess, list[list[str]]]:
    """Run required_checks_gate.py --once with a fake gh that logs every invocation's argv."""
    bin_dir = _write_gh_stub(tmp_path, wf_lines, check_lines, statuses_lines, fail_fetch)
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    cmd = [
        sys.executable,
        str(GATE_SCRIPT),
        "--once",
        "--post-status",
        "--repo",
        "o/r",
        "--ref",
        "deadbeef",
        "--self",
        "required-checks",
        "--bound",
        str(BOUND),
        "--now",
        NOW_ISO,
        "--exclude-workflow",
        AGGREGATOR_PATH,
        "--ignore-check",
        "Evaluate required checks",
        "--ignore-check",
        "required-checks",
        "--allow-skip",
        "Semgrep SAST",
        "--target-url",
        "https://github.com/o/r/actions/runs/42",
        *(extra_args or []),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    log_file = tmp_path / "gh_calls.jsonl"
    calls = [
        json.loads(line)
        for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return res, calls


@pytest.mark.parametrize(
    ("check_conclusion", "expected_state"),
    [("success", "success"), ("failure", "failure")],
)
def test_once_post_status_posts_expected_state_and_exits_zero(
    tmp_path: Path, check_conclusion: str, expected_state: str
):
    wf_line = json.dumps(_wf("ci", ".github/workflows/ci.yml")) + "\n"
    long_name = "Compile Kernel " + ("x" * 160)
    check_line = json.dumps(_check(long_name, check_conclusion)) + "\n"
    res, calls = _run_once_with_stub(tmp_path, wf_lines=wf_line, check_lines=check_line)
    assert res.returncode == 0, res.stderr
    post_calls = [c for c in calls if "POST" in c]
    assert len(post_calls) == 1
    post = post_calls[0]
    assert "repos/o/r/statuses/deadbeef" in post
    assert f"state={expected_state}" in post
    assert "context=required-checks" in post
    assert "target_url=https://github.com/o/r/actions/runs/42" in post
    desc_arg = next(arg for arg in post if arg.startswith("description="))
    desc_val = desc_arg.split("=", 1)[1]
    assert len(desc_val) <= 140


def test_failed_status_update_attempts_pending_and_exits_one(tmp_path: Path):
    (tmp_path / "fail-post").touch()
    res, calls = _run_once_with_stub(
        tmp_path, wf_lines=json.dumps(_wf()), check_lines=json.dumps(_check("compile", "failure"))
    )
    assert res.returncode == 1
    posts = [c for c in calls if "POST" in c]
    assert len(posts) == 2 and "state=failure" in posts[0] and "state=pending" in posts[1]


def test_once_fetch_error_posts_pending_and_exits_one(tmp_path: Path):
    res, calls = _run_once_with_stub(tmp_path, wf_lines="", check_lines="", fail_fetch=True)
    assert res.returncode == 1
    assert "::error::evaluation failed:" in res.stderr
    post_calls = [c for c in calls if "POST" in c]
    assert len(post_calls) == 1
    post = post_calls[0]
    assert "state=pending" in post
    assert "context=required-checks" in post


def test_once_only_if_pending_skips_settled_and_evaluates_pending(tmp_path: Path):
    wf_line = json.dumps(_wf("ci", ".github/workflows/ci.yml")) + "\n"
    check_line = json.dumps(_check("REUSE lint", "success")) + "\n"
    settled_lines = (
        '{"id": 1, "context": "required-checks", "state": "pending"}\n'
        '{"id": 2, "context": "required-checks", "state": "success", '
        '"description": "1 check runs passed"}\n'
    )
    res_settled, calls_settled = _run_once_with_stub(
        tmp_path,
        wf_lines=wf_line,
        check_lines=check_line,
        statuses_lines=settled_lines,
        extra_args=["--only-if-pending"],
    )
    assert res_settled.returncode == 0
    assert "already settled" in res_settled.stdout
    assert [c for c in calls_settled if "POST" in c] == []

    pending_dir = tmp_path / "pending"
    pending_dir.mkdir()
    pending_lines = '{"id": 3, "context": "required-checks", "state": "pending"}\n'
    res_pending, calls_pending = _run_once_with_stub(
        pending_dir,
        wf_lines=wf_line,
        check_lines=check_line,
        statuses_lines=pending_lines,
        extra_args=["--only-if-pending"],
    )
    assert res_pending.returncode == 0
    assert [c for c in calls_pending if "POST" in c] != []


def test_superseded_suites():
    wfs = [
        _wf("ci", ".github/workflows/ci.yml", run_id=10, check_suite_id=100),
        _wf("ci", ".github/workflows/ci.yml", run_id=11, check_suite_id=101),
        _wf("build-matrix", ".github/workflows/build-matrix.yml", run_id=20, check_suite_id=200),
        _wf("standalone", path="", run_id=30, check_suite_id=300),
        _wf("standalone", path="", run_id=31, check_suite_id=301),
        _wf("no-suite", path="no-suite.yml", run_id=40, check_suite_id=None),
        _wf("no-suite", path="no-suite.yml", run_id=41, check_suite_id=401),
        _wf("aggregator", path=AGGREGATOR_PATH, run_id=50, check_suite_id=500),
        _wf("aggregator", path=AGGREGATOR_PATH, run_id=51, check_suite_id=501),
    ]
    assert gate.superseded_suites(wfs) == {100, 300, 500}


def test_scheduled_suites():
    wfs = [
        _wf("push-run", event="push", check_suite_id=100),
        _wf("pr-run", event="pull_request", check_suite_id=101),
        _wf("downstream-wf", event="workflow_run", check_suite_id=200),
        _wf("scheduled-wf", event="schedule", check_suite_id=201),
        _wf("no-suite-downstream", event="workflow_run", check_suite_id=None),
    ]
    assert gate.scheduled_suites(wfs) == {200, 201}


def test_decide_positive_downstream_skipped_build_matrix_passes():
    """Bug (b): workflow_run/schedule job skips when matrix is empty; gate passes."""
    wf_nvidia = _wf(
        "nvidia-open-module",
        path=".github/workflows/nvidia-open-module.yml",
        event="workflow_run",
        conclusion="success",
        check_suite_id=500,
        run_id=50,
    )
    wf_ci = _wf("ci", ".github/workflows/ci.yml", run_id=60, check_suite_id=600)
    checks = [
        _check("Lint & Pytest Quality Gates", "success", run_id=1, check_suite=600),
        _check(
            "Build NVIDIA Open Module (${{ matrix.stream }})",
            "skipped",
            run_id=2,
            check_suite=500,
        ),
    ]
    state, desc = gate.decide(
        checks, [wf_nvidia, wf_ci], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "success"
    assert desc == "1 passed, 1 skipped, 0 review limits"


def test_decide_negative_planted_skipped_check_in_push_event_fails():
    """Planted (b): skipped check in a push event suite must still fail."""
    wf_nvidia = _wf(
        "nvidia-open-module",
        path=".github/workflows/nvidia-open-module.yml",
        event="push",
        conclusion="success",
        check_suite_id=500,
        run_id=50,
    )
    wf_ci = _wf("ci", ".github/workflows/ci.yml", run_id=60, check_suite_id=600)
    checks = [
        _check("Lint & Pytest Quality Gates", "success", run_id=1, check_suite=600),
        _check(
            "Build NVIDIA Open Module (${{ matrix.stream }})",
            "skipped",
            run_id=2,
            check_suite=500,
        ),
    ]
    state, desc = gate.decide(
        checks, [wf_nvidia, wf_ci], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert "Build NVIDIA Open Module (${{ matrix.stream }}): skipped" in desc


def test_decide_negative_downstream_workflow_failed_with_skipped_check():
    """Bug (b) negative: workflow_run failing still fails even with skipped check."""
    wf_nvidia = _wf(
        "nvidia-open-module",
        path=".github/workflows/nvidia-open-module.yml",
        event="workflow_run",
        conclusion="failure",
        check_suite_id=500,
        run_id=50,
    )
    wf_ci = _wf("ci", ".github/workflows/ci.yml", run_id=60, check_suite_id=600)
    checks = [
        _check("Lint & Pytest Quality Gates", "success", run_id=1, check_suite=600),
        _check(
            "Build NVIDIA Open Module (${{ matrix.stream }})",
            "skipped",
            run_id=2,
            check_suite=500,
        ),
    ]
    state, desc = gate.decide(
        checks, [wf_nvidia, wf_ci], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert "nvidia-open-module: failure" in desc


def test_decide_positive_superseded_workflow_run_failing_check_ignored():
    """Hardening (a): check runs from superseded workflow runs do not fail the gate."""
    wf_old = _wf("ci", ".github/workflows/ci.yml", run_id=10, check_suite_id=100)
    wf_new = _wf("ci", ".github/workflows/ci.yml", run_id=11, check_suite_id=101)
    checks = [
        _check("Old Job", "failure", run_id=1, check_suite=100),
        _check("New Job", "success", run_id=2, check_suite=101),
    ]
    state, desc = gate.decide(
        checks, [wf_old, wf_new], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "success"
    assert desc == "1 check runs passed"


def test_decide_negative_planted_failing_check_in_newest_suite_fails():
    """Planted (a): failing check in newest run's suite fails."""
    wf_old = _wf("ci", ".github/workflows/ci.yml", run_id=10, check_suite_id=100)
    wf_new = _wf("ci", ".github/workflows/ci.yml", run_id=11, check_suite_id=101)
    checks = [
        _check("Old Job", "success", run_id=1, check_suite=100),
        _check("New Job", "failure", run_id=2, check_suite=101),
    ]
    state, desc = gate.decide(
        checks, [wf_old, wf_new], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert "New Job: failure" in desc


def test_decide_negative_planted_failing_check_without_check_suite_fails():
    """Planted (a): failing check with no check_suite key continues to fail."""
    wf = _wf("ci", ".github/workflows/ci.yml", run_id=10, check_suite_id=100)
    checks = [
        _check("Lint & Pytest Quality Gates", "success", run_id=1, check_suite=100),
        _check("Legacy Failing Check", "failure", run_id=2),
    ]
    state, desc = gate.decide(
        checks, [wf], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert "Legacy Failing Check: failure" in desc


def _workflow_allow_skip() -> frozenset[str]:
    text = (REPO_ROOT / AGGREGATOR_PATH).read_text(encoding="utf-8")
    return frozenset(re.findall(r'--allow-skip "([^"]+)"', text))


def test_workflow_allow_skip_matches_declared_set():
    """Workflow allow-skip flags match ALLOW_SKIP and include no external app check names."""
    workflow_allowed = _workflow_allow_skip()
    assert workflow_allowed == ALLOW_SKIP
    assert "Sourcery review" not in workflow_allowed
    assert "CodeRabbit" not in workflow_allowed


def _sourcery_quota_check(**overrides: object) -> dict:
    item: dict[str, object] = {
        "id": 701,
        "name": "Sourcery review",
        "status": "completed",
        "conclusion": "skipped",
        "completed_at": "2026-12-27T21:00:00Z",
        "check_suite": 901,
        "app": {"id": 48477, "slug": "sourcery-ai"},
        "output": {
            "title": "⏭️ Skipped",
            "summary": (
                "Sorry @example, Sourcery didn't review this pull request. "
                "You've used all 10,000 of your free open source reviewed lines for this month.\n\n"
                "If you need more lines, choose a plan."
            ),
        },
    }
    item.update(overrides)
    return item


LINE_LIMIT = (
    "Sorry @example, your pull request changes 3,041 lines, "
    "which is over the Open Source limit of 2,500 lines. "
    "[Choose a plan](https://app.sourcery.ai/dashboard/billing?connection=github&owner=example"
    "&from_surface=github_bot&intent=pull_request_line_limit&placement=check&choose_plan=1) "
    "to review up to 10,000."
)


# Sourcery also writes the notice without the plans, as in check run 163883459016.
SHORT_LINE_LIMIT = LINE_LIMIT.split(" [")[0]


def _line_limit_check(summary: str) -> dict:
    return _sourcery_quota_check(output={"title": gate.SOURCERY_SKIP_TITLE, "summary": summary})


def _coderabbit_rate_limit_check(**overrides: object) -> dict:
    item: dict[str, object] = {
        "id": 702,
        "name": "CodeRabbit",
        "status": "completed",
        "conclusion": "neutral",
        "completed_at": "2026-12-27T21:01:00Z",
        "check_suite": 902,
        "app": {"id": 347564, "slug": "coderabbitai"},
        "output": {
            "title": "Review rate limited",
            "summary": (
                "Result: Rate limited - Review rate limited\n\n"
                "Review rate limit exceeded for this repository."
            ),
        },
    }
    item.update(overrides)
    return item


def test_verified_sourcery_quota_and_coderabbit_rate_limit_pass():
    """Positive identification passes completed Sourcery quota skip and CodeRabbit rate limit."""
    sourcery = _sourcery_quota_check()
    coderabbit = _coderabbit_rate_limit_check()
    coderabbit_crlf = _coderabbit_rate_limit_check(
        id=703,
        output={
            "title": "Review rate limited",
            "summary": "Result: Rate limited - Review rate limited\r\nDetails after CRLF.",
        },
    )
    coderabbit_single = _coderabbit_rate_limit_check(
        id=704,
        output={
            "title": "Review rate limited",
            "summary": "Result: Rate limited - Review rate limited",
        },
    )
    for item in (sourcery, coderabbit, coderabbit_crlf, coderabbit_single):
        assert gate.is_quota_limited(item) is True

    checks = [_check("REUSE lint", "success", run_id=1), sourcery, coderabbit]
    assert gate.evaluate(checks, "required-checks", _workflow_allow_skip()) == []
    state, desc = gate.decide(
        checks, [_wf()], "required-checks", set(ALLOW_SKIP), EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "success"
    assert desc == "1 passed, 0 skipped, 2 review limits"


def test_normal_successful_sourcery_and_coderabbit_checks_still_pass():
    """Completed Sourcery and CodeRabbit runs concluding success pass normally."""
    checks = [
        _check("REUSE lint", "success", run_id=1),
        _sourcery_quota_check(
            conclusion="success",
            output={"title": "Reviewed", "summary": "No issues found."},
        ),
        _coderabbit_rate_limit_check(
            conclusion="success",
            output={"title": "Review completed", "summary": "All clean."},
        ),
    ]
    state, desc = gate.decide(
        checks, [_wf()], "required-checks", set(ALLOW_SKIP), EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "success"
    assert desc == "3 check runs passed"


PLANTED_BAD_QUOTA_CHECKS = [
    pytest.param(_check("Sourcery review", "skipped", run_id=10), id="sourcery-name-only"),
    pytest.param(_check("CodeRabbit", "neutral", run_id=11), id="coderabbit-name-only"),
    pytest.param(_sourcery_quota_check(app=None), id="sourcery-app-none"),
    pytest.param(_sourcery_quota_check(app={}), id="sourcery-app-empty"),
    pytest.param(
        _sourcery_quota_check(app={"id": None, "slug": "sourcery-ai"}),
        id="sourcery-app-id-none",
    ),
    pytest.param(
        _sourcery_quota_check(app={"id": "48477", "slug": "sourcery-ai"}),
        id="sourcery-app-id-str",
    ),
    pytest.param(
        _sourcery_quota_check(app={"id": 48477.0, "slug": "sourcery-ai"}),
        id="sourcery-app-id-float",
    ),
    pytest.param(
        _sourcery_quota_check(app={"id": 15368, "slug": "github-actions"}),
        id="sourcery-github-actions-app",
    ),
    pytest.param(
        _sourcery_quota_check(app={"id": 347564, "slug": "sourcery-ai"}),
        id="sourcery-wrong-app-id",
    ),
    pytest.param(
        _sourcery_quota_check(app={"id": 48477, "slug": "sourcery"}),
        id="sourcery-wrong-slug",
    ),
    pytest.param(
        _sourcery_quota_check(app={"id": 48477, "slug": "coderabbitai"}),
        id="sourcery-swapped-slug",
    ),
    pytest.param(_sourcery_quota_check(name="Sourcery"), id="sourcery-wrong-name"),
    pytest.param(_sourcery_quota_check(name="sourcery review"), id="sourcery-wrong-case"),
    pytest.param(_sourcery_quota_check(output=None), id="sourcery-output-none"),
    pytest.param(_sourcery_quota_check(output={}), id="sourcery-output-empty"),
    pytest.param(
        _sourcery_quota_check(
            output={"title": "Skipped", "summary": gate.SOURCERY_QUOTA_SUMMARY},
        ),
        id="sourcery-title-without-emoji",
    ),
    pytest.param(
        _sourcery_quota_check(
            output={"title": "⏭ Skipped", "summary": gate.SOURCERY_QUOTA_SUMMARY},
        ),
        id="sourcery-title-without-fe0f",
    ),
    pytest.param(
        _sourcery_quota_check(
            output={"title": "⏭️ Skipped ", "summary": gate.SOURCERY_QUOTA_SUMMARY},
        ),
        id="sourcery-title-trailing-space",
    ),
    pytest.param(
        _sourcery_quota_check(
            output={"title": "Review rate limited", "summary": gate.SOURCERY_QUOTA_SUMMARY},
        ),
        id="sourcery-swapped-title",
    ),
    pytest.param(
        _sourcery_quota_check(output={"title": "⏭️ Skipped", "summary": None}),
        id="sourcery-summary-none",
    ),
    pytest.param(
        _sourcery_quota_check(output={"title": "⏭️ Skipped", "summary": ""}),
        id="sourcery-summary-empty",
    ),
    pytest.param(
        _sourcery_quota_check(
            output={
                "title": "⏭️ Skipped",
                "summary": (
                    "You've used all 5,000 of your free open source reviewed lines for this month."
                ),
            },
        ),
        id="sourcery-quota-lookalike-count",
    ),
    pytest.param(
        _sourcery_quota_check(
            output={
                "title": "⏭️ Skipped",
                "summary": "You've used all 10,000 of your free open source reviewed lines",
            },
        ),
        id="sourcery-quota-lookalike-truncated",
    ),
    pytest.param(
        _sourcery_quota_check(
            output={"title": "⏭️ Skipped", "summary": "Skipped due to branch configuration."},
        ),
        id="sourcery-non-quota-skip",
    ),
    pytest.param(_coderabbit_rate_limit_check(app=None), id="coderabbit-app-none"),
    pytest.param(_coderabbit_rate_limit_check(app={}), id="coderabbit-app-empty"),
    pytest.param(
        _coderabbit_rate_limit_check(app={"id": None, "slug": "coderabbitai"}),
        id="coderabbit-app-id-none",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(app={"id": "347564", "slug": "coderabbitai"}),
        id="coderabbit-app-id-str",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(app={"id": 15368, "slug": "github-actions"}),
        id="coderabbit-github-actions-app",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(app={"id": 48477, "slug": "coderabbitai"}),
        id="coderabbit-wrong-app-id",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(app={"id": 347564, "slug": "coderabbit"}),
        id="coderabbit-wrong-slug",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(name="CodeRabbit review"),
        id="coderabbit-wrong-name",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(name="coderabbit"),
        id="coderabbit-wrong-case",
    ),
    pytest.param(_coderabbit_rate_limit_check(output=None), id="coderabbit-output-none"),
    pytest.param(_coderabbit_rate_limit_check(output={}), id="coderabbit-output-empty"),
    pytest.param(
        _coderabbit_rate_limit_check(
            output={
                "title": "Rate limited",
                "summary": gate.CODERABBIT_RATE_LIMIT_FIRST_LINE,
            },
        ),
        id="coderabbit-wrong-title",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(
            output={
                "title": "review rate limited",
                "summary": gate.CODERABBIT_RATE_LIMIT_FIRST_LINE,
            },
        ),
        id="coderabbit-title-wrong-case",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(
            output={
                "title": "Review rate limited ",
                "summary": gate.CODERABBIT_RATE_LIMIT_FIRST_LINE,
            },
        ),
        id="coderabbit-title-trailing-space",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(
            output={"title": "Review rate limited", "summary": None},
        ),
        id="coderabbit-summary-none",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(
            output={"title": "Review rate limited", "summary": ""},
        ),
        id="coderabbit-summary-empty",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(
            output={
                "title": "Review rate limited",
                "summary": f"\n{gate.CODERABBIT_RATE_LIMIT_FIRST_LINE}",
            },
        ),
        id="coderabbit-summary-second-line-after-blank",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(
            output={
                "title": "Review rate limited",
                "summary": f"Overview\n{gate.CODERABBIT_RATE_LIMIT_FIRST_LINE}",
            },
        ),
        id="coderabbit-summary-second-line",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(
            output={
                "title": "Review rate limited",
                "summary": f"{gate.CODERABBIT_RATE_LIMIT_FIRST_LINE} (retry later)",
            },
        ),
        id="coderabbit-summary-first-line-extra-suffix",
    ),
    pytest.param(
        _coderabbit_rate_limit_check(
            output={
                "title": "Review rate limited",
                "summary": "Result: Rate limited",
            },
        ),
        id="coderabbit-summary-lookalike-short",
    ),
]


@pytest.mark.parametrize("bad_check", PLANTED_BAD_QUOTA_CHECKS)
def test_planted_quota_lookalikes_and_invalid_fields_stay_red(bad_check: dict):
    """Every missing field, wrong app, wrong title or quota lookalike must fail closed."""
    assert gate.is_quota_limited(bad_check) is False
    expected = f"{bad_check['name']}: {bad_check['conclusion']}"
    checks = [_check("REUSE lint", "success", run_id=1), bad_check]
    assert gate.evaluate(checks, "required-checks", _workflow_allow_skip()) == [expected]
    state, desc = gate.decide(
        checks, [_wf()], "required-checks", set(ALLOW_SKIP), EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert desc == expected


@pytest.mark.parametrize(
    "conclusion",
    ["failure", "cancelled", "timed_out", "neutral", "action_required", "stale", None],
)
def test_sourcery_with_non_skipped_conclusion_stays_red_even_with_quota_output(conclusion):
    """Sourcery runs with any non-skipped conclusion fail even when quota metadata is present."""
    bad = _sourcery_quota_check(conclusion=conclusion)
    assert gate.is_quota_limited(bad) is False
    runs = [bad, _check("REUSE lint", run_id=2)]
    result = gate.evaluate(runs, "required-checks", _workflow_allow_skip())
    assert result == [f"Sourcery review: {conclusion}"]


@pytest.mark.parametrize(
    "conclusion",
    ["failure", "cancelled", "timed_out", "skipped", "action_required", "stale", None],
)
def test_coderabbit_with_non_neutral_conclusion_stays_red_even_with_rate_limit_output(conclusion):
    """CodeRabbit runs with any non-neutral conclusion fail even when rate-limit text is present."""
    bad = _coderabbit_rate_limit_check(conclusion=conclusion)
    assert gate.is_quota_limited(bad) is False
    runs = [bad, _check("REUSE lint", run_id=2)]
    result = gate.evaluate(runs, "required-checks", _workflow_allow_skip())
    assert result == [f"CodeRabbit: {conclusion}"]


@pytest.mark.parametrize("status", ["in_progress", "queued", "pending", "waiting", None, ""])
def test_non_completed_quota_runs_never_match(status):
    """Quota identification matches completed runs only; stale or pending statuses never pass."""
    for builder in (_sourcery_quota_check, _coderabbit_rate_limit_check):
        stale = builder(status=status)
        assert gate.is_quota_limited(stale) is False
        expected = [f"{stale['name']}: {stale['conclusion']}"]
        checks = [_check("REUSE lint", "success", run_id=1), stale]
        assert gate.evaluate(checks, "required-checks", _workflow_allow_skip()) == expected
        state_stale, _ = gate.decide(
            checks, [_wf()], "required-checks", set(ALLOW_SKIP), EXCLUDED, BOUND, NOW, IGNORED
        )
        assert state_stale == "failure"

        uncompleted = builder(status=status, completed_at=None)
        pending_checks = [_check("REUSE lint", "success", run_id=1), uncompleted]
        state_pending, _ = gate.decide(
            pending_checks,
            [_wf()],
            "required-checks",
            set(ALLOW_SKIP),
            EXCLUDED,
            BOUND,
            NOW,
            IGNORED,
        )
        assert state_pending == "pending"


RAW_CHECK_RUNS_API_PAGE = {
    "total_count": 3,
    "check_runs": [
        {
            "id": 101,
            "node_id": "CR_kwDO1",
            "name": "REUSE lint",
            "status": "completed",
            "conclusion": "success",
            "completed_at": "2026-12-27T21:00:00Z",
            "check_suite": {"id": 600},
            "app": {"id": 15368, "slug": "github-actions", "name": "GitHub Actions"},
            "output": {"title": None, "summary": None, "text": None},
        },
        {
            "id": 102,
            "node_id": "CR_kwDO2",
            "name": "Sourcery review",
            "status": "completed",
            "conclusion": "skipped",
            "completed_at": "2026-12-27T21:01:00Z",
            "check_suite": {"id": 901},
            "app": {"id": 48477, "slug": "sourcery-ai", "name": "Sourcery"},
            "output": {
                "title": "⏭️ Skipped",
                "summary": (
                    "Sorry @example, Sourcery didn't review this pull request. "
                    "You've used all 10,000 of your free open source reviewed lines "
                    "for this month.\n"
                    "See billing settings."
                ),
                "text": "extra unprojected field",
            },
        },
        {
            "id": 103,
            "node_id": "CR_kwDO3",
            "name": "CodeRabbit",
            "status": "completed",
            "conclusion": "neutral",
            "completed_at": "2026-12-27T21:02:00Z",
            "check_suite": {"id": 902},
            "app": {"id": 347564, "slug": "coderabbitai", "name": "CodeRabbit"},
            "output": {
                "title": "Review rate limited",
                "summary": (
                    "Result: Rate limited - Review rate limited\r\n\r\n"
                    "Please wait before requesting another review."
                ),
                "text": "extra unprojected details",
            },
        },
    ],
}


def _project_with_jq(page: dict, jq_expr: str) -> list[dict]:
    jq_bin = shutil.which("jq")
    assert jq_bin is not None, "jq is required to verify gh --jq projection"
    proc = subprocess.run(
        [jq_bin, "-c", jq_expr],
        input=json.dumps(page),
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def test_gh_jq_projection_preserves_quota_fields_and_planted_omissions_fail():
    """CHECK_RUNS_JQ projects app and output fields; dropping any projected subfield fails closed."""
    allowed = _workflow_allow_skip()
    projected = _project_with_jq(RAW_CHECK_RUNS_API_PAGE, gate.CHECK_RUNS_JQ)
    assert gate.evaluate(projected, "required-checks", allowed) == []

    expected = ["Sourcery review: skipped", "CodeRabbit: neutral"]
    legacy_jq = (
        ".check_runs[] | {id, name, status, conclusion, completed_at, check_suite: .check_suite.id}"
    )
    legacy_runs = _project_with_jq(RAW_CHECK_RUNS_API_PAGE, legacy_jq)
    assert gate.evaluate(legacy_runs, "required-checks", allowed) == expected

    partial_jqs = [
        (
            ".check_runs[] | {id, name, status, conclusion, completed_at, "
            "check_suite: .check_suite.id, app: {slug: .app.slug}, "
            "output: {title: .output.title, summary: .output.summary}}"
        ),
        (
            ".check_runs[] | {id, name, status, conclusion, completed_at, "
            "check_suite: .check_suite.id, app: {id: .app.id}, "
            "output: {title: .output.title, summary: .output.summary}}"
        ),
        (
            ".check_runs[] | {id, name, status, conclusion, completed_at, "
            "check_suite: .check_suite.id, app: {id: .app.id, slug: .app.slug}, "
            "output: {summary: .output.summary}}"
        ),
        (
            ".check_runs[] | {id, name, status, conclusion, completed_at, "
            "check_suite: .check_suite.id, app: {id: .app.id, slug: .app.slug}, "
            "output: {title: .output.title}}"
        ),
    ]
    for bad_jq in partial_jqs:
        bad_runs = _project_with_jq(RAW_CHECK_RUNS_API_PAGE, bad_jq)
        assert gate.evaluate(bad_runs, "required-checks", allowed) == expected


def _write_raw_jq_gh_stub(tmp_path: Path) -> dict[str, str]:
    jq_bin = shutil.which("jq")
    assert jq_bin is not None, "jq is required to verify gh --jq projection"
    wf_raw = {"workflow_runs": [_wf("ci", ".github/workflows/ci.yml", check_suite_id=600)]}
    (tmp_path / "wf.json").write_text(json.dumps(wf_raw), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gh"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, subprocess, sys\n"
        f"root = pathlib.Path({str(tmp_path)!r})\n"
        'with (root / "gh_calls.jsonl").open("a", encoding="utf-8") as fh:\n'
        "    fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if '-X' in sys.argv and 'POST' in sys.argv:\n"
        "    print('{}')\n"
        "    sys.exit(0)\n"
        "expr = sys.argv[sys.argv.index('--jq') + 1]\n"
        "target = 'wf.json' if any('actions/runs' in a for a in sys.argv) else 'checks.json'\n"
        f"subprocess.run([{jq_bin!r}, '-c', expr, str(root / target)], check=True, timeout=10)\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}


def _invoke_once_against_raw_page(
    tmp_path: Path, env: dict[str, str], page: dict, *flags: str
) -> list[str]:
    (tmp_path / "checks.json").write_text(json.dumps(page), encoding="utf-8")
    (tmp_path / "gh_calls.jsonl").write_text("", encoding="utf-8")
    cmd = [
        sys.executable,
        str(GATE_SCRIPT),
        "--once",
        *flags,
        "--post-status",
        "--repo",
        "o/r",
        "--ref",
        "deadbeef",
        "--self",
        "required-checks",
        "--bound",
        str(BOUND),
        "--now",
        NOW_ISO,
        "--exclude-workflow",
        AGGREGATOR_PATH,
        "--ignore-check",
        "Evaluate required checks",
        "--ignore-check",
        "required-checks",
        "--allow-skip",
        "Semgrep SAST",
        "--allow-skip",
        "Trivy Filesystem CVE Scan",
        "--allow-skip",
        "verify-tool-release",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False, timeout=30)
    assert res.returncode == 0, res.stderr
    calls = [
        json.loads(line)
        for line in (tmp_path / "gh_calls.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    posts = [c for c in calls if "POST" in c]
    assert len(posts) == 1
    return posts[0]


def test_once_end_to_end_executes_gh_jq_projection_on_raw_api_payloads(tmp_path: Path):
    """End-to-end --once executes the --jq passed to gh against raw GitHub API responses."""
    env = _write_raw_jq_gh_stub(tmp_path)
    ok_post = _invoke_once_against_raw_page(tmp_path, env, RAW_CHECK_RUNS_API_PAGE)
    assert "state=success" in ok_post
    assert "description=1 passed, 0 skipped, 2 review limits" in ok_post

    partial = json.loads(json.dumps(RAW_CHECK_RUNS_API_PAGE))
    partial["check_runs"].pop()
    waiting = _invoke_once_against_raw_page(tmp_path, env, partial, "--pull-request")
    assert "state=pending" in waiting
    assert "description=waiting on CodeRabbit" in waiting

    bad_page = json.loads(json.dumps(RAW_CHECK_RUNS_API_PAGE))
    bad_page["check_runs"][2]["output"]["title"] = "Review skipped"
    bad_post = _invoke_once_against_raw_page(tmp_path, env, bad_page)
    assert "state=failure" in bad_post
    assert "description=CodeRabbit: neutral" in bad_post


def test_quota_notices_alone_cannot_verify_a_commit():
    """Neither polling nor a scheduled sweep can count a quota notice as a real check."""
    notices = [_sourcery_quota_check(), _coderabbit_rate_limit_check()]
    for checks in (notices[:1], notices[1:], notices):
        assert gate.evaluate(checks, "required-checks", _workflow_allow_skip())
        state, _ = gate.decide(
            checks, [], "required-checks", set(ALLOW_SKIP), EXCLUDED, BOUND, NOW, IGNORED
        )
        assert state != "success"


def test_quota_and_allowed_skips_are_not_positive_verification():
    checks = [_sourcery_quota_check(), _check("Semgrep SAST", "skipped", run_id=7)]
    state, description = gate.decide(
        checks, [_wf()], "required-checks", set(ALLOW_SKIP), EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert "nothing was verified" in description


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [("success", "failure", "failure"), ("failure", "success", "success")],
)
def test_sweep_replaces_stale_terminal_status(tmp_path, old, new, expected):
    result, calls = _run_once_with_stub(
        tmp_path,
        wf_lines=json.dumps(_wf()) + "\n",
        check_lines=json.dumps(_check("Sourcery review", new)) + "\n",
        statuses_lines=json.dumps({"id": 8, "context": "required-checks", "state": old}) + "\n",
        extra_args=["--only-if-pending"],
    )
    assert result.returncode == 0
    [post] = [call for call in calls if "POST" in call]
    assert f"state={expected}" in post


@pytest.mark.parametrize("quota", [_coderabbit_rate_limit_check, _sourcery_quota_check])
def test_review_quota_does_not_replace_another_apps_check(quota):
    verification = _check("CI", "success", run_id=12)
    limited = quota(id=11)
    failed = quota(id=10, conclusion="failure", app={"id": 123, "slug": "another-app"})
    for rows in ([limited, failed], [failed, limited]):
        state, reason = gate.decide(
            [verification, *rows], [_wf()], "required-checks", set(ALLOW_SKIP), EXCLUDED, BOUND, NOW
        )
        assert state == "failure"
        assert failed["name"] in reason
    replacement = dict(failed, id=13, conclusion="success")
    assert gate.latest([failed, replacement]) == [replacement]
    assert gate.latest([replacement, failed]) == [replacement]


@pytest.mark.parametrize("quota", [_coderabbit_rate_limit_check, _sourcery_quota_check])
def test_review_quota_cannot_clear_the_same_apps_failure(quota):
    verification = _check("CI", "success", run_id=12)
    limited = quota(id=11)
    failed = quota(id=9, conclusion="failure")
    repeated = quota(id=10)
    passed = quota(id=13, conclusion="success")
    for rows in ([limited, repeated, failed], [failed, repeated, limited]):
        state, reason = gate.decide(
            [verification, *rows], [_wf()], "required-checks", set(ALLOW_SKIP), EXCLUDED, BOUND, NOW
        )
        assert state == "failure"
        assert failed["name"] in reason
        assert gate.latest([passed, *rows]) == [passed]
        assert gate.latest([*rows, passed]) == [passed]
    assert gate.latest([failed, passed, quota(id=14)]) == [quota(id=14)]


def test_fetch_requests_the_prior_results_for_each_app(monkeypatch):
    def run(command, **kwargs):
        assert "--paginate" in command
        assert "repos/org/repo/commits/head/check-runs?filter=all&per_page=100" in command
        return subprocess.CompletedProcess(command, 0, stdout="")

    monkeypatch.setattr(gate.subprocess, "run", run)
    assert gate.fetch("org/repo", "head", 1) == []


def test_fetch_preserves_active_failure_until_superseded_suites_are_removed(monkeypatch):
    old = _wf(run_id=10, check_suite_id=100)
    active = _wf(run_id=11, check_suite_id=101)
    records = [
        _check("tests", "failure", run_id=10, check_suite=101),
        _check("tests", "success", run_id=11, check_suite=100),
        _check("lint", "success", run_id=12, check_suite=101),
    ]
    for item in records:
        item["app"] = {"id": 42}
    page = "\n".join(map(json.dumps, records))
    monkeypatch.setattr(gate, "_gh", lambda *_: page)
    checks = gate.fetch("org/repo", "head", 1)
    state, reason = gate.decide(
        checks, [old, active], "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW, IGNORED
    )
    assert state == "failure"
    assert "tests: failure" in reason


@pytest.mark.parametrize(
    "summary",
    [
        pytest.param(gate.SOURCERY_QUOTA_SUMMARY, id="bare-sentence"),
        pytest.param(f"## Sourcery review\n\n{gate.SOURCERY_QUOTA_SUMMARY}", id="review-heading"),
        pytest.param(f"## Quota reached\n\n{gate.SOURCERY_QUOTA_SUMMARY}", id="quota-heading"),
        pytest.param(f"Quota notice:\n{gate.SOURCERY_QUOTA_SUMMARY}", id="notice-heading"),
        pytest.param(LINE_LIMIT.split(", which")[0], id="line-limit-cut-short"),
        pytest.param(f"{SHORT_LINE_LIMIT} Review failed.", id="short-line-limit-with-more-text"),
        pytest.param(
            SHORT_LINE_LIMIT.replace("3,041", "2,500"), id="short-line-limit-not-exceeded"
        ),
        pytest.param(f"Skipped by configuration.\n\n{LINE_LIMIT}", id="line-limit-quoted-later"),
        pytest.param(f"{LINE_LIMIT} Review failed.", id="line-limit-with-more-text"),
        pytest.param(LINE_LIMIT.replace("3,041", "2,500"), id="line-limit-not-exceeded"),
        pytest.param(LINE_LIMIT.replace("3,041", "many"), id="line-limit-without-count"),
        pytest.param(LINE_LIMIT.replace("2,500", "250"), id="line-limit-other-limit"),
        pytest.param(
            LINE_LIMIT.replace("app.sourcery.ai", "app.sourcery.example"),
            id="line-limit-other-site",
        ),
        pytest.param(
            "Sorry @example, this account has used its review budget of "
            "2,500,000 diff characters for the last 7 days.",
            id="weekly-budget",
        ),
    ],
)
def test_other_sourcery_skip_reasons_fail(summary):
    """Any wording besides the two accepted notices stays red."""
    item = _sourcery_quota_check()
    item["output"]["summary"] = summary
    assert not gate.is_quota_limited(item)


@pytest.mark.parametrize("notice", [LINE_LIMIT, SHORT_LINE_LIMIT], ids=["plans", "short"])
@pytest.mark.parametrize("lines", ["2,501", "3,041", "1,234,567"])
def test_sourcery_line_limit_notice_passes(lines, notice):
    item = _line_limit_check(notice.replace("3,041", lines) + "\n\n<!-- details -->")
    checks = [_check("REUSE lint", "success", run_id=1), item]
    assert gate.is_quota_limited(item)
    assert gate.evaluate(checks, "required-checks", _workflow_allow_skip()) == []


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"conclusion": "failure"}, id="failed"),
        pytest.param({"conclusion": "neutral"}, id="neutral"),
        pytest.param({"status": "in_progress", "conclusion": None}, id="pending"),
        pytest.param({"app": {"id": 15368, "slug": "github-actions"}}, id="other-app"),
        pytest.param({"name": "Sourcery"}, id="other-name"),
        pytest.param({"output": {"title": "Skipped", "summary": LINE_LIMIT}}, id="other-title"),
    ],
)
def test_line_limit_wording_never_excuses_another_result(overrides):
    item = _line_limit_check(LINE_LIMIT) | overrides
    checks = [_check("REUSE lint", "success", run_id=1), item]
    assert not gate.is_quota_limited(item)
    assert gate.evaluate(checks, "required-checks", _workflow_allow_skip()) != []


def test_line_limit_notice_does_not_clear_a_failed_review():
    failed = _line_limit_check("Found a blocking issue.") | {"id": 700, "conclusion": "failure"}
    checks = [_check("REUSE lint", "success", run_id=1), failed, _line_limit_check(LINE_LIMIT)]
    kept = gate.latest(checks)
    assert gate.evaluate(kept, "required-checks", _workflow_allow_skip()) == [
        "Sourcery review: failure"
    ]


def test_sourcery_quota_sentence_must_be_the_reported_reason():
    quota = gate.SOURCERY_QUOTA_SUMMARY
    item = _sourcery_quota_check()
    item["output"]["summary"] = f"Sorry @example, Sourcery didn't review this pull request. {quota}"
    assert gate.is_quota_limited(item)
    item["output"]["summary"] = f"Skipped due to configuration.\n\nExample message: {quota}"
    assert not gate.is_quota_limited(item)


def test_poll_filters_superseded_success_before_deduplication(monkeypatch):
    workflows = [_wf(run_id=10, check_suite_id=100), _wf(run_id=11, check_suite_id=101)]
    runs = [
        _check("tests", "failure", run_id=10, check_suite=101),
        _check("tests", "success", run_id=11, check_suite=100),
        _check("lint", "success", run_id=12, check_suite=101),
    ]
    for item in runs:
        item["app"] = {"id": 42}
    monkeypatch.setattr(gate, "fetch_workflow_runs", lambda *_: workflows)
    monkeypatch.setattr(gate, "fetch", lambda *_: runs)
    args = ["--repo", "o/r", "--ref", "head", "--self", "required-checks", "--interval", "0"]
    assert gate.main(args) == 1


@pytest.mark.parametrize("app", [None, {}, {"id": "42"}, {"id": False}, {"id": 0}])
def test_unidentified_success_cannot_replace_failure(app):
    bad = _check("tests", "failure", run_id=10)
    good = _check("tests", "success", run_id=11)
    bad["app"] = good["app"] = app
    assert gate.evaluate(gate.latest([bad, good]), "required-checks", set()) == ["tests: failure"]


@pytest.mark.parametrize("conclusion", ["startup_failure", "cancelled", "failure"])
def test_poll_refuses_replacement_with_no_checks(monkeypatch, conclusion, capsys):
    workflows = [
        _wf(run_id=10, check_suite_id=100),
        _wf(run_id=11, check_suite_id=101, conclusion=conclusion),
    ]
    runs = [
        _check("tests", "failure", run_id=10, check_suite=100),
        _check("lint", "success", run_id=12, check_suite=102),
    ]
    monkeypatch.setattr(gate, "fetch_workflow_runs", lambda *_: workflows)
    monkeypatch.setattr(gate, "fetch", lambda *_: runs)
    args = ["--repo", "o/r", "--ref", "head", "--self", "required-checks", "--interval", "0"]
    assert gate.main(args) == 1
    assert f"build-matrix: {conclusion}" in capsys.readouterr().err


@pytest.mark.parametrize("exclude", [None, "other.yml", AGGREGATOR_PATH])
def test_poll_requires_own_workflow_exclusion_when_running_on_target(monkeypatch, capsys, exclude):
    workflow = _wf(
        "required-aggregator", AGGREGATOR_PATH, status="in_progress", run_id=59, check_suite_id=51
    )
    runs = [_check("required-checks", None, status="in_progress", check_suite=51), _check("lint")]
    monkeypatch.setenv("GITHUB_RUN_ID", "59")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(gate, "fetch_workflow_runs", lambda *_: [workflow])
    monkeypatch.setattr(gate, "fetch", lambda *_: runs)
    args = [
        "--repo",
        "o/r",
        "--ref",
        "head",
        "--self",
        "required-checks",
        "--interval",
        "0",
        "--timeout",
        "1",
    ]
    if exclude:
        args.extend(["--exclude-workflow", exclude])
    rc = gate.main(args)
    output = capsys.readouterr()
    if exclude == AGGREGATOR_PATH:
        assert rc == 0
    else:
        assert rc == 1 and f"--exclude-workflow {AGGREGATOR_PATH}" in output.err
        assert "waiting on" not in output.out and "deadline" not in output.err


def test_poll_ignored_success_cannot_verify_quota_only_result(monkeypatch, capsys):
    runs = [_check("aggregator"), _sourcery_quota_check()]
    monkeypatch.setattr(gate, "fetch_workflow_runs", lambda *_: [])
    monkeypatch.setattr(gate, "fetch", lambda *_: runs)
    args = ["--repo", "o/r", "--ref", "head", "--self", "required-checks", "--interval", "0"]
    assert gate.main([*args, "--ignore-check", "aggregator"]) == 1
    assert "nothing was verified" in capsys.readouterr().err


@pytest.mark.parametrize(("event", "code"), [("schedule", 0), ("workflow_run", 0), ("push", 1)])
def test_poll_uses_same_skip_eligibility_as_the_sweep(monkeypatch, event, code):
    runs = [_check("lint"), _check("weekly", "skipped", run_id=12, check_suite=123)]
    workflows = [_wf(event=event, check_suite_id=123)]
    monkeypatch.setattr(gate, "fetch_workflow_runs", lambda *_: workflows)
    monkeypatch.setattr(gate, "fetch", lambda *_: runs)
    args = ["--repo", "o/r", "--ref", "head", "--self", "required-checks", "--interval", "0"]
    assert gate.main(args) == code


def test_review_presence_is_scoped_to_pull_requests():
    ci = _check("CI")
    pull = _wf(event="pull_request")
    sourcery = _sourcery_quota_check()
    rabbit = _coderabbit_rate_limit_check()
    impostor = dict(rabbit, conclusion="success", app={"id": 123, "slug": "coderabbitai"})
    args = ("required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW)
    for partial in ([ci], [ci, sourcery], [ci, rabbit], [ci, sourcery, impostor]):
        state, reason = gate.decide(partial, [pull], *args)
        assert state == "pending"
        assert "waiting" in reason
    fake_notice = dict(impostor, conclusion="neutral")
    assert gate.decide([ci, sourcery, fake_notice], [pull], *args)[0] == "failure"
    assert gate.decide([ci], [], *args, pull_request=True)[0] == "pending"
    assert gate.decide([ci], [_wf(event="push")], *args)[0] == "success"
    assert gate.decide([ci, sourcery, rabbit], [pull], *args) == (
        "success",
        "1 passed, 0 skipped, 2 review limits",
    )
    assert gate.decide([_check("CI", "failure")], [pull], *args)[0] == "failure"


def test_distinct_workflows_keep_same_app_failures():
    app = {"id": 15368, "slug": "github-actions"}
    failed = dict(_check("Build", "failure", run_id=1, check_suite=10), app=app)
    passed = dict(_check("Build", run_id=2, check_suite=20), app=app)
    workflows = [
        _wf("linux", "linux.yml", check_suite_id=10),
        _wf("windows", "windows.yml", check_suite_id=20, run_id=11),
    ]
    for rows in ([failed, passed], [passed, failed]):
        state, reason = gate.decide(
            rows, workflows, "required-checks", ALLOW_SKIP, EXCLUDED, BOUND, NOW
        )
        assert state == "failure"
        assert "Build" in reason
    assert gate.latest([failed, dict(passed, check_suite=10)]) == [dict(passed, check_suite=10)]


def test_poll_keeps_waiting_for_a_missing_review(monkeypatch, capsys):
    """The reason must survive every further poll, so an odd last poll still names the review."""
    ci, sourcery, rabbit = _check("CI"), _sourcery_quota_check(), _coderabbit_rate_limit_check()
    polls = [[ci, sourcery]] * 3
    monkeypatch.setattr(gate, "fetch_workflow_runs", lambda *_: [_wf(event="pull_request")])
    monkeypatch.setattr(gate, "fetch", lambda *_: polls.pop(0) if polls else [ci, sourcery, rabbit])
    args = ["--repo", "o/r", "--ref", "head", "--self", "required-checks", "--interval", "0"]
    assert gate.main(args) == 0
    assert "waiting on CodeRabbit" in capsys.readouterr().out
    monkeypatch.setattr(gate, "fetch", lambda *_: [ci, sourcery])
    for timeout in ("1", "2", "3"):
        assert gate.main([*args, "--timeout", timeout]) == 1
        assert "still pending: waiting on CodeRabbit" in capsys.readouterr().err


def test_poll_requires_reviews_on_request(monkeypatch, capsys):
    """A branch tested before its pull request opens has no pull_request run."""
    monkeypatch.setattr(gate, "fetch_workflow_runs", lambda *_: [_wf(event="workflow_dispatch")])
    monkeypatch.setattr(gate, "fetch", lambda *_: [_check("CI")])
    args = ["--repo", "o/r", "--ref", "head", "--self", "required-checks", "--interval", "0"]
    assert gate.main([*args, "--timeout", "1"]) == 0
    assert gate.main([*args, "--timeout", "1", "--pull-request"]) == 1
    assert "waiting on Sourcery review, CodeRabbit" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("previous", "state", "duplicate"),
    [
        (None, "pending", False),
        (("pending", "waiting on CodeRabbit"), "pending", True),
        (("pending", "waiting on 1: ci"), "pending", False),
        (("success", "waiting on CodeRabbit"), "pending", False),
        (("success", "16 check runs passed"), "success", False),
        (("failure", "waiting on CodeRabbit"), "failure", True),
        (("pending", "waiting on CodeRabbit"), "success", False),
    ],
)
def test_sweep_repeats_no_status(previous, state, duplicate):
    """A head that waits for days would otherwise reach the forge's status limit."""
    assert gate.is_duplicate_status(previous, state, "waiting on CodeRabbit") is duplicate


def test_sweep_does_not_post_the_same_wait_twice(tmp_path):
    check = json.dumps({**_check("CI"), "app": {"id": 15368, "slug": "github-actions"}}) + "\n"
    status = {"id": 5, "context": "required-checks", "state": "pending"}
    for seen, posts in (("waiting on Sourcery review, CodeRabbit", 0), ("waiting on 1: CI", 1)):
        case = tmp_path / str(posts)
        case.mkdir()
        res, calls = _run_once_with_stub(
            case,
            wf_lines=json.dumps(_wf(event="pull_request")) + "\n",
            check_lines=check,
            statuses_lines=json.dumps({**status, "description": seen}) + "\n",
            extra_args=["--only-if-pending"],
        )
        assert res.returncode == 0, res.stderr
        posted = [call for call in calls if "POST" in call]
        assert len(posted) == posts
        assert all("description=waiting on Sourcery review, CodeRabbit" in c for c in posted)


def test_commit_on_the_default_branch_needs_no_review_despite_a_pull_request_run():
    args = ([_check("CI")], [_wf(event="pull_request")], "required-checks", set(), set(), 60)
    assert gate.decide(*args, NOW_ISO)[0] == "pending"
    assert gate.decide(*args, NOW_ISO, pull_request=True)[0] == "pending"
    assert gate.decide(*args, NOW_ISO, pull_request=False)[0] == "success"


@pytest.mark.parametrize("error", [ValueError("cut off"), KeyError("id"), gate.FetchError("down")])
def test_poll_retries_an_unreadable_answer(monkeypatch, error):
    answers = [error]

    def fetch(*_):
        if answers:
            raise answers.pop()
        return [_check("CI")]

    monkeypatch.setattr(gate, "fetch_workflow_runs", lambda *_: [_wf(event="push")])
    monkeypatch.setattr(gate, "fetch", fetch)
    args = ["--repo", "o/r", "--ref", "head", "--self", "required-checks", "--interval", "0"]
    assert gate.main([*args, "--timeout", "3"]) == 0
    answers.extend([error] * 9)
    assert gate.main([*args, "--timeout", "1"]) == 1


@pytest.mark.parametrize("event", ["workflow_run", "schedule", "push"])
@pytest.mark.parametrize(
    ("position", "required"),
    [("identical", False), ("behind", False), ("ahead", True), ("diverged", True), ("", True)],
)
def test_aggregator_requires_reviews_unless_the_commit_is_on_main(
    tmp_path, event, position, required
):
    """A run started by hand can finish before the pull request exists, so its event proves nothing."""
    workflow = yaml.safe_load((REPO_ROOT / AGGREGATOR_PATH).read_text(encoding="utf-8"))
    step = workflow["jobs"]["evaluate"]["steps"][-1]
    stubs = {
        "gh": f'echo "$*" > "{tmp_path}/gh.txt"\n[ -n "{position}" ] && echo "{position}"\n',
        "python3": f'printf "%s\\n" "$@" > "{tmp_path}/args.txt"\n',
    }
    for name, body in stubs.items():
        stub = tmp_path / name
        stub.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
        stub.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "REPO": "o/r",
        "EVENT_NAME": event,
        "DEFAULT_BRANCH": "main",
        "GITHUB_SHA": "b" * 40,
        "SHA": "a" * 40,
        "TARGET_URL": "https://example.com/run",
    }
    subprocess.run(["bash", "-c", step["run"]], env=env, check=True, timeout=30)
    args = (tmp_path / "args.txt").read_text(encoding="utf-8").splitlines()
    assert ("--pull-request" in args) is required
    assert ("--no-pull-request" in args) is not required
    assert ("--only-if-pending" in args) is (event == "schedule")
    assert f"repos/o/r/compare/main...{'a' * 40}" in (tmp_path / "gh.txt").read_text(
        encoding="utf-8"
    )
    (tmp_path / "gh.txt").unlink()
    subprocess.run(
        ["bash", "-c", step["run"]], env={**env, "GITHUB_SHA": env["SHA"]}, check=True, timeout=30
    )
    args = (tmp_path / "args.txt").read_text(encoding="utf-8").splitlines()
    assert "--pull-request" not in args
    assert not (tmp_path / "gh.txt").exists(), "the default branch's head needs no lookup"
    # A schedule event's payload does not promise a repository object; the ref is always set.
    assert step["env"]["DEFAULT_BRANCH"] == "${{ github.ref_name }}"
