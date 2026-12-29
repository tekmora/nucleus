# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""Pytest strict skip enforcement gated by NUCLEUS_STRICT_SKIPS=1."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

CI_SKIPS_FILENAME = "ci-skips.json"
STRICT_SKIPS_ENV = "NUCLEUS_STRICT_SKIPS"
ENTRY_KEYS = {"test", "reason", "job"}
MAX_DECLARED_SKIPS = 256


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    keys = [key for key, _ in pairs]
    repeated = sorted({key for key in keys if keys.count(key) > 1})
    if repeated:
        raise ValueError(f"repeated JSON key: {', '.join(repeated)}")
    return dict(pairs)


def _base_nodeid(nodeid: str) -> str:
    module_path, sep, remainder = nodeid.partition("::")
    if not sep:
        return nodeid
    return f"{module_path}::{remainder.split('[', 1)[0]}"


def _skip_reason(report: pytest.CollectReport | pytest.TestReport) -> str:
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        raw = str(longrepr[2])
    elif longrepr is not None:
        raw = str(longrepr)
    elif hasattr(report, "wasxfail"):
        raw = f"xfail: {report.wasxfail}"
    else:
        raw = ""
    cleaned = raw.removeprefix("Skipped:").strip()
    if cleaned == "Skipped":
        cleaned = ""
    return cleaned or "skipped without reason"


def _validate_entry(index: int, entry: object, path: Path) -> str:
    if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
        raise pytest.UsageError(f"{path}: entry {index} must carry keys {sorted(ENTRY_KEYS)}")
    for key in sorted(ENTRY_KEYS):
        val = entry[key]
        if not isinstance(val, str) or not val.strip():
            raise pytest.UsageError(f"{path}: entry {index} has empty or non-string {key!r}")
    test_id = str(entry["test"])
    if "::" not in test_id or "[" in test_id or "]" in test_id:
        raise pytest.UsageError(
            f"{path}: entry {index} test {test_id!r} must be an exact test id without parameters"
        )
    return test_id


def _load_declared_skips(path: Path) -> frozenset[str]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except (OSError, ValueError) as exc:
        raise pytest.UsageError(f"cannot load {path}: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {"skips"} or not isinstance(data["skips"], list):
        raise pytest.UsageError(f"{path}: expected top-level object with 'skips' list")
    entries = data["skips"]
    if len(entries) > MAX_DECLARED_SKIPS:
        raise pytest.UsageError(f"{path}: more than {MAX_DECLARED_SKIPS} declared skips")
    declared: set[str] = set()
    for index, entry in enumerate(entries):
        test_id = _validate_entry(index, entry, path)
        if test_id in declared:
            raise pytest.UsageError(f"{path}: duplicate test id {test_id!r}")
        declared.add(test_id)
    return frozenset(declared)


class _StrictSkipsPlugin:
    def __init__(self, declared: frozenset[str]) -> None:
        self.declared = declared
        self.undeclared: list[tuple[str, str]] = []

    def _record(self, report: pytest.CollectReport | pytest.TestReport) -> None:
        if report.outcome != "skipped":
            return
        if _base_nodeid(report.nodeid) not in self.declared:
            self.undeclared.append((report.nodeid, _skip_reason(report)))

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        self._record(report)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self._record(report)

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if not self.undeclared:
            return
        ok_codes = (int(pytest.ExitCode.OK), int(pytest.ExitCode.NO_TESTS_COLLECTED))
        if int(exitstatus) in ok_codes:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        if session.config.pluginmanager.get_plugin("terminalreporter") is None:
            for nodeid, reason in self.undeclared:
                print(f"ERROR: undeclared skip: {nodeid}: {reason}", file=sys.stderr)

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        if not self.undeclared:
            return
        terminalreporter.section(f"undeclared skipped tests ({STRICT_SKIPS_ENV}=1)", sep="=")
        for nodeid, reason in self.undeclared:
            terminalreporter.write_line(f"ERROR: undeclared skip: {nodeid}: {reason}")


def pytest_configure(config: pytest.Config) -> None:
    if os.environ.get(STRICT_SKIPS_ENV) != "1":
        return
    manifest = Path(__file__).resolve().with_name(CI_SKIPS_FILENAME)
    declared = _load_declared_skips(manifest)
    config.pluginmanager.register(_StrictSkipsPlugin(declared), "nucleus-strict-skips")
