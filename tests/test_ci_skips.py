# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""Strict skipped-test gate (NUCLEUS_STRICT_SKIPS=1) and declared CI skip manifest."""

from __future__ import annotations

import ast
import copy
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFTEST = REPO_ROOT / "tests" / "conftest.py"
CI_SKIPS = REPO_ROOT / "tests" / "ci-skips.json"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

ENTRY_KEYS = {"test", "reason", "job"}
FORBIDDEN_DECLARED = {"tests/test_check_tool_release.py::test_real_repo_tag_nucleus_v0_4_0"}
REQUIRED_STRICT_STEPS = ("Run Makefile Gates", "Pytest on Python 3.14")
UKI_TEST_FILES = ("tests/test_package_uki.py", "tests/test_stage_release_uki.py")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise ValueError(f"repeated JSON key: {', '.join(repeated)}")
    return dict(pairs)


def _find_func_in_body(body: list[ast.stmt], name: str) -> bool:
    return name.startswith("test_") and any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
        for node in body
    )


def _test_exists(repo_root: Path, test_id: str) -> bool:
    file_rel, sep, qualname = test_id.partition("::")
    if not sep or not file_rel.startswith("tests/") or not file_rel.endswith(".py"):
        return False
    path = repo_root / file_rel
    if not path.is_file():
        return False
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    parts = qualname.split("::")
    if len(parts) == 1:
        return _find_func_in_body(tree.body, parts[0])
    if len(parts) == 2:
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == parts[0]:
                return _find_func_in_body(node.body, parts[1])
    return False


def _job_runs_file(job: dict, file_rel: str) -> bool:
    pattern = re.compile(rf"(?<![\w/.-]){re.escape(file_rel)}(?![\w/.-])")
    for step in job.get("steps") or []:
        run = step.get("run", "")
        if "pytest" in run and pattern.search(run):
            return True
    return False


def _entry_shape_problems(index: int, entry: object) -> list[str]:
    if not isinstance(entry, dict):
        return [f"entry {index}: not an object"]
    if set(entry) != ENTRY_KEYS:
        return [f"entry {index}: keys {sorted(entry)} != {sorted(ENTRY_KEYS)}"]
    bad = [
        key
        for key in sorted(ENTRY_KEYS)
        if not isinstance(entry[key], str) or not entry[key].strip()
    ]
    return [f"entry {index}: empty or non-string {key}" for key in bad]


def _entry_target_problems(test_id: str, job_id: str, repo_root: Path, jobs: dict) -> list[str]:
    problems: list[str] = []
    if "[" in test_id or "]" in test_id:
        problems.append(f"{test_id}: must not carry parameters")
    elif "::" not in test_id:
        problems.append(f"{test_id}: must name an exact test, not a module")
    elif not _test_exists(repo_root, test_id):
        problems.append(f"{test_id}: test does not exist")
    if test_id in FORBIDDEN_DECLARED:
        problems.append(f"{test_id}: must run in lint-and-test, not be declared skipped")
    file_rel = test_id.partition("::")[0]
    if job_id not in jobs:
        problems.append(f"{test_id}: unknown ci.yml job {job_id!r}")
    elif file_rel and not _job_runs_file(jobs[job_id], file_rel):
        problems.append(f"{test_id}: job {job_id!r} has no pytest step naming {file_rel}")
    return problems


def ci_skips_problems(raw_text: str, repo_root: Path, ci_parsed: dict) -> list[str]:
    try:
        data = json.loads(raw_text, object_pairs_hook=_unique_object)
    except ValueError as exc:
        return [f"invalid JSON: {exc}"]
    if not isinstance(data, dict) or set(data) != {"skips"} or not isinstance(data["skips"], list):
        return ["top-level JSON must be an object with a 'skips' list"]
    jobs = (ci_parsed or {}).get("jobs") or {}
    problems: list[str] = []
    seen: set[str] = set()
    for index, entry in enumerate(data["skips"]):
        shape = _entry_shape_problems(index, entry)
        if shape:
            problems.extend(shape)
            continue
        assert isinstance(entry, dict)
        test_id = str(entry["test"])
        if test_id in seen:
            problems.append(f"{test_id}: declared more than once")
        seen.add(test_id)
        problems.extend(_entry_target_problems(test_id, str(entry["job"]), repo_root, jobs))
    return problems


def _lint_strict_env_problems(steps: list[dict]) -> list[str]:
    by_name = {step.get("name"): step for step in steps}
    problems: list[str] = []
    for step_name in REQUIRED_STRICT_STEPS:
        step = by_name.get(step_name)
        if step is None:
            problems.append(f"lint-and-test missing step {step_name!r}")
        elif (step.get("env") or {}).get("NUCLEUS_STRICT_SKIPS") != "1":
            problems.append(f"step {step_name!r} missing env NUCLEUS_STRICT_SKIPS='1'")
    return problems


def _lint_history_problems(steps: list[dict]) -> list[str]:
    """The tool-release test needs a release tag and origin/main, so the checkout is full."""
    checkouts = [s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@")]
    if checkouts and all((s.get("with") or {}).get("fetch-depth") == 0 for s in checkouts):
        return []
    return ["lint-and-test checkout must fetch the full history (fetch-depth: 0)"]


def _uki_job_problems(steps: list[dict]) -> list[str]:
    problems: list[str] = []
    install_runs = "\n".join(
        step.get("run", "") for step in steps if "apt-get install" in step.get("run", "")
    )
    for pkg in ("gcc", "libc6-dev"):
        if not re.search(rf"(?<![\w-]){re.escape(pkg)}(?![\w-])", install_runs):
            problems.append(f"uki-real-ukify missing package {pkg} needed by stage_release_uki.sh")
    pytest_steps = [step.get("run", "") for step in steps if "pytest" in step.get("run", "")]
    if not pytest_steps:
        return [*problems, "uki-real-ukify has no pytest step"]
    run = "\n".join(pytest_steps)
    for test_file in UKI_TEST_FILES:
        if not re.search(rf"(?<![\w/.-]){re.escape(test_file)}(?![\w/.-])", run):
            problems.append(f"uki-real-ukify pytest step does not run {test_file}")
    if "--junitxml=" not in run or 'skipped="0"' not in run:
        problems.append("uki-real-ukify pytest step missing zero-skip junitxml check")
    return problems


def ci_workflow_problems(ci_parsed: dict) -> list[str]:
    jobs = (ci_parsed or {}).get("jobs") or {}
    lint_steps = (jobs.get("lint-and-test") or {}).get("steps") or []
    uki_steps = (jobs.get("uki-real-ukify") or {}).get("steps") or []
    return [
        *_lint_strict_env_problems(lint_steps),
        *_lint_history_problems(lint_steps),
        *_uki_job_problems(uki_steps),
    ]


def _run_throwaway(
    tmp_path: Path,
    files: dict[str, str],
    declared: list[dict[str, str]] | None,
    strict: str | None,
) -> subprocess.CompletedProcess[str]:
    assert CONFTEST.is_file(), f"missing {CONFTEST}"
    suite = tmp_path / "tests"
    suite.mkdir(parents=True, exist_ok=True)
    shutil.copy2(CONFTEST, suite / "conftest.py")
    if declared is not None:
        (suite / "ci-skips.json").write_text(
            json.dumps({"skips": declared}, indent=2) + "\n", encoding="utf-8"
        )
    for name, source in files.items():
        (suite / name).write_text(source, encoding="utf-8")
    env = {key: val for key, val in os.environ.items() if key != "NUCLEUS_STRICT_SKIPS"}
    if strict is not None:
        env["NUCLEUS_STRICT_SKIPS"] = strict
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "tests"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_strict_mode_refuses_undeclared_call_and_setup_skips(tmp_path: Path) -> None:
    files = {
        "test_throwaway.py": (
            "import pytest\n\n"
            "@pytest.fixture\n"
            "def skip_fixture():\n"
            "    pytest.skip('planted setup skip reason')\n\n"
            "def test_ok():\n"
            "    assert True\n\n"
            "def test_call_skip():\n"
            "    pytest.skip('planted call skip reason')\n\n"
            "def test_setup_skip(skip_fixture):\n"
            "    assert True\n"
        )
    }
    res = _run_throwaway(tmp_path, files, declared=[], strict="1")
    output = res.stdout + res.stderr
    assert res.returncode != 0
    assert "tests/test_throwaway.py::test_call_skip" in output
    assert "planted call skip reason" in output
    assert "tests/test_throwaway.py::test_setup_skip" in output
    assert "planted setup skip reason" in output


@pytest.mark.parametrize(
    ("module_body", "expected_reason"),
    [
        (
            "import pytest\npytest.skip('planted module skip reason', allow_module_level=True)\n",
            "planted module skip reason",
        ),
        (
            "import pytest\npytest.importorskip('planted_nonexistent_pkg_xyz')\n",
            "planted_nonexistent_pkg_xyz",
        ),
    ],
    ids=["allow-module-level", "importorskip"],
)
def test_strict_mode_refuses_module_level_collection_skip(
    tmp_path: Path, module_body: str, expected_reason: str
) -> None:
    files = {
        "test_ok.py": "def test_ok():\n    assert True\n",
        "test_mod_skip.py": module_body,
    }
    res = _run_throwaway(tmp_path, files, declared=[], strict="1")
    output = res.stdout + res.stderr
    assert res.returncode != 0
    assert "tests/test_mod_skip.py" in output
    assert expected_reason in output


def test_strict_mode_accepts_declared_skips_including_parametrized(tmp_path: Path) -> None:
    files = {
        "test_declared.py": (
            "import pytest\n\n"
            "def test_ok():\n"
            "    assert True\n\n"
            "def test_plain_skip():\n"
            "    pytest.skip('runs in other job')\n\n"
            "@pytest.mark.parametrize('case', ['alpha', 'beta::gamma'])\n"
            "def test_param_skip(case):\n"
            "    pytest.skip(f'runs in other job: {case}')\n"
        )
    }
    declared = [
        {
            "test": "tests/test_declared.py::test_plain_skip",
            "reason": "runs in job-a",
            "job": "job-a",
        },
        {
            "test": "tests/test_declared.py::test_param_skip",
            "reason": "runs in job-b",
            "job": "job-b",
        },
    ]
    res = _run_throwaway(tmp_path, files, declared=declared, strict="1")
    assert res.returncode == 0, res.stdout + res.stderr


def test_strict_mode_refuses_undeclared_skip_alongside_declared_one(tmp_path: Path) -> None:
    files = {
        "test_mixed.py": (
            "import pytest\n\n"
            "def test_declared():\n"
            "    pytest.skip('declared skip')\n\n"
            "def test_rogue():\n"
            "    pytest.skip('rogue skip reason')\n"
        )
    }
    declared = [
        {
            "test": "tests/test_mixed.py::test_declared",
            "reason": "runs elsewhere",
            "job": "other-job",
        }
    ]
    res = _run_throwaway(tmp_path, files, declared=declared, strict="1")
    output = res.stdout + res.stderr
    assert res.returncode != 0
    assert "tests/test_mixed.py::test_rogue" in output
    assert "rogue skip reason" in output


def test_strict_mode_refuses_missing_manifest(tmp_path: Path) -> None:
    files = {"test_ok.py": "def test_ok():\n    assert True\n"}
    res = _run_throwaway(tmp_path, files, declared=None, strict="1")
    assert res.returncode != 0
    assert "ci-skips.json" in res.stdout + res.stderr


def test_unset_env_leaves_skip_behaviour_unchanged(tmp_path: Path) -> None:
    files = {
        "test_ok.py": "def test_ok():\n    assert True\n",
        "test_skip.py": "import pytest\ndef test_s():\n    pytest.skip('local skip')\n",
        "test_mod.py": "import pytest\npytest.skip('local mod skip', allow_module_level=True)\n",
    }
    res = _run_throwaway(tmp_path, files, declared=None, strict=None)
    assert res.returncode == 0, res.stdout + res.stderr


def test_ci_skips_manifest_entries_exist_and_match_ci_workflow() -> None:
    assert CI_SKIPS.is_file(), f"missing {CI_SKIPS}"
    ci_parsed = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert ci_skips_problems(CI_SKIPS.read_text(encoding="utf-8"), REPO_ROOT, ci_parsed) == []


@pytest.mark.parametrize(
    ("raw_override", "entry_override", "expected"),
    [
        ('{"skips": [], "skips": []}', None, "repeated JSON key"),
        ("[]", None, "top-level JSON"),
        (
            None,
            {"test": "tests/test_lint_pins.py::test_red_fixture_fails_live[docker-tag.yml]"},
            "must not carry parameters",
        ),
        (None, {"test": "tests/test_lint_pins.py"}, "must name an exact test"),
        (None, {"test": "tests/test_missing_file.py::test_x"}, "test does not exist"),
        (None, {"test": "tests/test_lint_pins.py::test_missing_func"}, "test does not exist"),
        (
            None,
            {"test": "tests/test_check_tool_release.py::test_real_repo_tag_nucleus_v0_4_0"},
            "must run in lint-and-test",
        ),
        (None, {"job": "nonexistent-job"}, "unknown ci.yml job"),
        (None, {"job": "governance"}, "has no pytest step naming"),
        (None, {"reason": "   "}, "empty or non-string reason"),
    ],
)
def test_ci_skips_problems_refuses_planted_defects(
    raw_override: str | None, entry_override: dict[str, str] | None, expected: str
) -> None:
    ci_parsed = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    base_entry = {
        "test": "tests/test_lint_pins.py::test_red_fixture_fails_live",
        "reason": "runs in Verify Action Pins Upstream",
        "job": "lint-and-test",
    }
    if raw_override is not None:
        raw = raw_override
    else:
        assert entry_override is not None
        raw = json.dumps({"skips": [{**base_entry, **entry_override}]})
    problems = ci_skips_problems(raw, REPO_ROOT, ci_parsed)
    assert any(expected in item for item in problems), problems


def test_ci_skips_problems_refuses_duplicate_test_entries() -> None:
    ci_parsed = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    entry = {
        "test": "tests/test_lint_pins.py::test_red_fixture_fails_live",
        "reason": "runs in Verify Action Pins Upstream",
        "job": "lint-and-test",
    }
    problems = ci_skips_problems(json.dumps({"skips": [entry, entry]}), REPO_ROOT, ci_parsed)
    assert any("declared more than once" in item for item in problems), problems


def test_ci_workflow_enforces_strict_skips_uki_stage_and_full_history() -> None:
    ci_parsed = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert ci_workflow_problems(ci_parsed) == []


def test_ci_workflow_problems_refuses_planted_defects() -> None:
    ci_parsed = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))

    # Planted: remove NUCLEUS_STRICT_SKIPS from Run Makefile Gates
    no_env = copy.deepcopy(ci_parsed)
    for step in no_env["jobs"]["lint-and-test"]["steps"]:
        if step.get("name") in REQUIRED_STRICT_STEPS:
            step.pop("env", None)
    problems = ci_workflow_problems(no_env)
    for step_name in REQUIRED_STRICT_STEPS:
        assert any(step_name in item for item in problems), problems

    # Planted: remove test_stage_release_uki.py from uki-real-ukify
    no_stage = copy.deepcopy(ci_parsed)
    for step in no_stage["jobs"]["uki-real-ukify"]["steps"]:
        if "pytest" in step.get("run", ""):
            step["run"] = step["run"].replace("tests/test_stage_release_uki.py", "")
    assert any("tests/test_stage_release_uki.py" in item for item in ci_workflow_problems(no_stage))

    # Planted: a depth-1 checkout, which carries no release tag
    shallow = copy.deepcopy(ci_parsed)
    for step in shallow["jobs"]["lint-and-test"]["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            step.pop("with", None)
    assert any("fetch-depth: 0" in item for item in ci_workflow_problems(shallow))
