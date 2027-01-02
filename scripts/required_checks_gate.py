#!/usr/bin/env python3
# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""Evaluate every other check run on a commit, in one-shot status mode or polling wait mode.

The aggregator used to accept ``skipped`` for every check, so a required job that was skipped
by a wrong condition counted as passed. Here a check run passes only with conclusion
``success``. A check named with ``--allow-skip`` may also be ``skipped``: that is for jobs a
change detector in the same run may exclude, and a separate required check (the Security
Scan Gate for Semgrep and Trivy) proves the skip was the detector's decision.

Check runs from superseded workflow runs (older runs of the same workflow path on the commit)
are dropped so obsolete or renamed jobs from earlier attempts do not block the gate. A check
run with conclusion ``skipped`` is also accepted when its check suite belongs to a
downstream-triggered workflow (event ``workflow_run`` or ``schedule``): matrix jobs in those
workflows skip by design via an ``if:`` condition when their plan matrix is empty, while the
workflow run's own conclusion still gates. Completed external review check runs that exhausted
quota or hit a rate limit pass only on strict positive identification of app ID, app slug,
check name, conclusion, output title and output summary (`is_quota_limited`).

Usage: required_checks_gate.py --repo <owner/name> --ref <sha> --self <check name>
                               [--allow-skip <check name>]... [--interval s] [--timeout s]
                               [--fetch-timeout s] [--once] [--bound s]
                               [--exclude-workflow <path>]... [--ignore-check <name>]...
                               [--now <iso8601>] [--post-status] [--target-url <url>]
                               [--only-if-pending] [--pull-request | --no-pull-request]

Reading workflow and check runs needs actions: read and checks: read.
Pass --pull-request to require both review apps even before PR workflows appear, and
--no-pull-request for a commit already on the default branch. Otherwise a pull_request run
on the commit decides.
When polling from Actions on the same commit, pass ``--exclude-workflow`` with the caller's
workflow path. A check name alone cannot identify the workflow running this command.

With ``--once``, the script inspects the commit's workflow runs and check runs without waiting
on a runner, decides ``(state, description)`` in ``{"pending", "success", "failure"}``, and with
``--post-status`` posts a commit status under ``--self``. It exits 0 whenever the status was
posted (or decided without ``--post-status``), and exits 1 only when fetching or posting failed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import UTC, datetime

STATUS_DESC_LIMIT = 140
CHECK_RUNS_JQ = (
    ".check_runs[] | {id, name, status, conclusion, completed_at, "
    "check_suite: .check_suite.id, "
    "app: {id: .app.id, slug: .app.slug}, "
    "output: {title: .output.title, summary: .output.summary}}"
)

SOURCERY_APP_ID = 48477
SOURCERY_APP_SLUG = "sourcery-ai"
SOURCERY_CHECK_NAME = "Sourcery review"
SOURCERY_SKIP_TITLE = "⏭️ Skipped"
SOURCERY_QUOTA_SUMMARY = (
    "You've used all 10,000 of your free open source reviewed lines for this month."
)
SOURCERY_LINE_LIMIT = 2500
SOURCERY_LINE_LIMIT_NOTICE = re.compile(
    r"Sorry @[A-Za-z0-9_-]+, your pull request changes ([0-9]{1,3}(?:,[0-9]{3})+) lines, "
    r"which is over the Open Source limit of 2,500 lines\."
    r"(?: \[Choose a plan\]\(https://app\.sourcery\.ai/dashboard/billing\?[A-Za-z0-9_=&-]+\) "
    r"to review up to 10,000\.)?"
)
SOURCERY_QUOTA_IDENTITY = (
    SOURCERY_APP_ID,
    SOURCERY_APP_SLUG,
    SOURCERY_CHECK_NAME,
    "skipped",
    SOURCERY_SKIP_TITLE,
)

CODERABBIT_APP_ID = 347564
CODERABBIT_APP_SLUG = "coderabbitai"
CODERABBIT_CHECK_NAME = "CodeRabbit"
CODERABBIT_RATE_LIMIT_TITLE = "Review rate limited"
CODERABBIT_RATE_LIMIT_FIRST_LINE = "Result: Rate limited - Review rate limited"
CODERABBIT_RATE_LIMIT_IDENTITY = (
    CODERABBIT_APP_ID,
    CODERABBIT_APP_SLUG,
    CODERABBIT_CHECK_NAME,
    "neutral",
    CODERABBIT_RATE_LIMIT_TITLE,
)


class FetchError(RuntimeError):
    """``gh api`` failed or did not answer in time."""


def _truncate(text: str) -> str:
    return text[:STATUS_DESC_LIMIT]


def _parse_iso(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _gh_api(api_args: list[str], timeout: float) -> str:
    try:
        return subprocess.run(
            ["gh", "api", *api_args],
            capture_output=True,
            text=True,
            check=True,
            timeout=timeout,
        ).stdout
    except subprocess.TimeoutExpired:
        raise FetchError(f"gh api did not answer within {timeout:g}s") from None
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip().splitlines()[-1:] or [""]
        raise FetchError(f"gh api failed (exit {exc.returncode}): {detail[0]}") from None


def fetch(repo: str, ref: str, timeout: float) -> list[dict]:
    """Every check run on the ref, all pages, projected by CHECK_RUNS_JQ."""
    try:
        out = _gh(repo, ref, timeout)
    except subprocess.TimeoutExpired:
        raise FetchError(f"gh api did not answer within {timeout:g}s") from None
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip().splitlines()[-1:] or [""]
        raise FetchError(f"gh api failed (exit {exc.returncode}): {detail[0]}") from None
    # decide() must remove superseded suites before choosing the newest run per app.
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def _gh(repo: str, ref: str, timeout: float) -> str:
    return subprocess.run(
        [
            "gh",
            "api",
            "--paginate",
            f"repos/{repo}/commits/{ref}/check-runs?filter=all&per_page=100",
            "--jq",
            CHECK_RUNS_JQ,
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=timeout,
    ).stdout


def fetch_workflow_runs(repo: str, ref: str, timeout: float) -> list[dict]:
    """Every workflow run on the ref, all pages."""
    out = _gh_api(
        [
            "--paginate",
            f"repos/{repo}/actions/runs?head_sha={ref}&per_page=100",
            "--jq",
            ".workflow_runs[] | {id, name, path, status, conclusion, created_at, run_attempt, event, check_suite_id}",
        ],
        timeout,
    )
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def check_key(run: dict) -> tuple[int | None, str, int | None]:
    app = run.get("app")
    app_id = app.get("id") if isinstance(app, dict) else None
    return (
        app_id if type(app_id) is int and app_id > 0 else None,
        run["name"],
        run.get("check_suite"),
    )


def latest(runs: list[dict]) -> list[dict]:
    """Only a newer run in the same suite from the same app can replace a check."""
    unidentified = []
    newest: dict[tuple[int | None, str, int | None], dict] = {}
    reviewed: dict[tuple[int | None, str, int | None], dict] = {}
    for run in runs:
        key = check_key(run)
        if key[0] is None:
            unidentified.append(run)
            continue
        if key not in newest or run["id"] > newest[key]["id"]:
            newest[key] = run
        if not is_quota_limited(run) and (key not in reviewed or run["id"] > reviewed[key]["id"]):
            reviewed[key] = run
    # An allowance notice is not a replacement review. Keep an unresolved result
    # visible, but never borrow an old success as positive evidence for the head.
    for key, prior in reviewed.items():
        if is_quota_limited(newest[key]) and prior["conclusion"] != "success":
            newest[key] = prior
    return unidentified + list(newest.values())


def latest_workflows(runs: list[dict], excluded: set[str]) -> list[dict]:
    """The newest workflow run for each workflow path, dropping excluded paths."""
    newest: dict[str, dict] = {}
    for run in runs:
        path = run.get("path") or run.get("name", "")
        if run.get("path") in excluded:
            continue
        if path not in newest or run["id"] > newest[path]["id"]:
            newest[path] = run
    return list(newest.values())


DOWNSTREAM_EVENTS = frozenset({"workflow_run", "schedule"})


def superseded_suites(workflow_runs: list[dict]) -> set[int]:
    """Check suite IDs of workflow runs superseded by a newer run of the same path."""
    newest: dict[str, dict] = {}
    for run in workflow_runs:
        path = run.get("path") or run.get("name", "")
        if path not in newest or run["id"] > newest[path]["id"]:
            newest[path] = run
    superseded: set[int] = set()
    for run in workflow_runs:
        path = run.get("path") or run.get("name", "")
        if run["id"] != newest[path]["id"]:
            suite_id = run.get("check_suite_id")
            if suite_id is not None:
                superseded.add(suite_id)
    return superseded


def scheduled_suites(workflow_runs: list[dict]) -> set[int]:
    """Check suite IDs of workflow runs triggered by downstream events."""
    return {
        run["check_suite_id"]
        for run in workflow_runs
        if run.get("event") in DOWNSTREAM_EVENTS and run.get("check_suite_id") is not None
    }


def finished(run: dict) -> bool:
    """Completed by status, or by a conclusion and completion time under a stale status."""
    if run["status"] == "completed":
        return True
    return run.get("conclusion") is not None and bool(run.get("completed_at"))


def pending(runs: list[dict]) -> list[str]:
    return sorted(r["name"] for r in runs if not finished(r))


def _first_line(text: str) -> str:
    return text.split("\n", 1)[0].rstrip("\r")


def sourcery_quota_reason(summary: str) -> bool:
    """Match the monthly quota or line-limit reason, never a quote in a later explanation."""
    reason = _first_line(summary)
    if limit := SOURCERY_LINE_LIMIT_NOTICE.fullmatch(reason):
        return int(limit[1].replace(",", "")) > SOURCERY_LINE_LIMIT
    prefix = r"Sorry @[A-Za-z0-9_-]+, Sourcery didn't review this pull request\. "
    return bool(re.fullmatch(prefix + re.escape(SOURCERY_QUOTA_SUMMARY), reason))


def is_quota_limited(run: dict) -> bool:
    """Whether a completed external review ended only from a quota, line or rate limit."""
    if run.get("status") != "completed":
        return False
    app = run.get("app")
    output = run.get("output")
    if not isinstance(app, dict) or not isinstance(output, dict):
        return False
    app_id = app.get("id")
    summary = output.get("summary")
    if not isinstance(app_id, int) or not isinstance(summary, str):
        return False
    identity = (
        app_id,
        app.get("slug"),
        run.get("name"),
        run.get("conclusion"),
        output.get("title"),
    )
    if identity == SOURCERY_QUOTA_IDENTITY:
        return sourcery_quota_reason(summary)
    if identity == CODERABBIT_RATE_LIMIT_IDENTITY:
        return _first_line(summary) == CODERABBIT_RATE_LIMIT_FIRST_LINE
    return False


def evaluate(
    runs: list[dict],
    self_name: str,
    allow_skip: set[str] | frozenset[str],
    skip_ok_suites: set[int] | frozenset[int] = frozenset(),
) -> list[str]:
    """One line per check run that did not pass; empty when all passed."""
    problems = []
    if not runs:
        return [f"no check run besides {self_name!r}; nothing was verified"]
    for run in runs:
        conclusion = run["conclusion"]
        allowed_skip = conclusion == "skipped" and (
            run["name"] in allow_skip or run.get("check_suite") in skip_ok_suites
        )
        if conclusion == "success" or allowed_skip or is_quota_limited(run):
            continue
        problems.append(f"{run['name']}: {conclusion}")
    if not problems and not any(run["conclusion"] == "success" for run in runs):
        return ["only skipped checks or quota notices were reported; nothing was verified"]
    return problems


PASSING_WORKFLOW_CONCLUSIONS = frozenset({"success", "skipped", "neutral"})


def active_runs(
    check_runs: list[dict], workflow_runs: list[dict], excluded: set[str], ignored: set[str]
) -> list[dict]:
    """Drop self and superseded suites before comparing any runs with identical names."""
    stale_suites = superseded_suites(workflow_runs)
    own = {
        run["check_suite_id"]
        for run in workflow_runs
        if run.get("path") in excluded
        and type(run.get("check_suite_id")) is int
        and run["check_suite_id"] > 0
    }
    # A name alone cannot excuse a failure or pending run. Without suite evidence,
    # an ignored success still cannot count as independent verification.
    excluded_suites = stale_suites | own
    current = latest([r for r in check_runs if r.get("check_suite") not in excluded_suites])
    return [r for r in current if r["name"] not in ignored or r.get("conclusion") != "success"]


def workflow_problems(workflows: list[dict]) -> list[str]:
    """A startup failure or cancellation may leave no failing check run at all."""
    return [
        f"{r['name']}: {r.get('conclusion')}"
        for r in workflows
        if r.get("conclusion") not in PASSING_WORKFLOW_CONCLUSIONS
    ]


def missing_reviews(checks: list[dict]) -> list[str]:
    """The check name alone does not establish which app ran it."""
    expected = (SOURCERY_QUOTA_IDENTITY[:3], CODERABBIT_RATE_LIMIT_IDENTITY[:3])
    present = set()
    for run in checks:
        app = run.get("app")
        if isinstance(app, dict):
            present.add((app.get("id"), app.get("slug"), run["name"]))
    return [identity[2] for identity in expected if identity not in present]


def success_description(checks: list[dict]) -> str:
    passed = sum(run["conclusion"] == "success" for run in checks)
    limited = sum(is_quota_limited(run) for run in checks)
    skipped = len(checks) - passed - limited
    if skipped or limited:
        return f"{passed} passed, {skipped} skipped, {limited} review limits"
    return f"{passed} check runs passed"


def decide(
    check_runs: list[dict],
    workflow_runs: list[dict],
    self_name: str,
    allow_skip: set[str],
    excluded: set[str],
    bound: int,
    now: str | datetime,
    ignored: set[str] | frozenset[str] = frozenset(),
    *,
    pull_request: bool | None = None,
) -> tuple[str, str]:
    """Pure one-shot decision returning (state, description) for commit status posting."""
    now_dt = _parse_iso(now)
    wf_latest = latest_workflows(workflow_runs, set(excluded))
    running = [r for r in wf_latest if r.get("status") != "completed"]
    if running:
        names = sorted(r["name"] for r in running)
        expired = any(
            (now_dt - _parse_iso(r["created_at"])).total_seconds() > bound for r in running
        )
        if expired:
            return "failure", _truncate(
                f"deadline of {bound}s passed; still running: {', '.join(names)}"
            )
        return "pending", _truncate(f"waiting on {len(names)}: {', '.join(names)}")
    ignore = {self_name} | set(ignored)
    checks = active_runs(check_runs, workflow_runs, excluded, ignore)
    waiting = pending(checks)
    if waiting:
        return "pending", _truncate(f"waiting on {len(waiting)}: {', '.join(waiting)}")
    problems = evaluate(
        checks,
        self_name,
        set(allow_skip),
        skip_ok_suites=scheduled_suites(workflow_runs),
    ) + workflow_problems(wf_latest)
    if problems:
        extra = f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""
        return "failure", _truncate(f"{problems[0]}{extra}")
    if pull_request is None:
        pull_request = any(run.get("event") == "pull_request" for run in workflow_runs)
    if pull_request:
        missing = missing_reviews(checks)
        if missing:
            return "pending", _truncate(f"waiting on {', '.join(missing)}")
    return "success", _truncate(success_description(checks))


def latest_status(repo: str, ref: str, context: str, timeout: float) -> tuple[str, str] | None:
    """Return the newest state and description for the requested commit and context."""
    out = _gh_api(
        [
            "--paginate",
            f"repos/{repo}/commits/{ref}/statuses?per_page=100",
            "--jq",
            ".[] | {id, context, state, description}",
        ],
        timeout,
    )
    entries = [json.loads(line) for line in out.splitlines() if line.strip()]
    matching = [s for s in entries if s.get("context") == context]
    if not matching:
        return None
    newest = max(matching, key=lambda s: s.get("id", 0))
    return newest.get("state") or "", newest.get("description") or ""


def is_duplicate_status(previous: tuple[str, str] | None, state: str, description: str) -> bool:
    """The forge caps statuses per commit, so a long wait must not repeat the same one."""
    return previous == (state, description)


def post_status(
    repo: str,
    ref: str,
    state: str,
    context: str,
    description: str,
    target_url: str,
    timeout: float,
) -> None:
    """Post a commit status on ref for context, truncating description to 140 chars."""
    api_args = [
        "-X",
        "POST",
        f"repos/{repo}/statuses/{ref}",
        "-f",
        f"state={state}",
        "-f",
        f"context={context}",
        "-f",
        f"description={_truncate(description)}",
    ]
    if target_url:
        api_args.extend(["-f", f"target_url={target_url}"])
    _gh_api(api_args, timeout)


def decision_for_args(
    args: argparse.Namespace, check_runs: list[dict], wf_runs: list[dict]
) -> tuple[str, str]:
    now_dt = _parse_iso(args.now) if args.now else datetime.now(UTC)
    return decide(
        check_runs,
        wf_runs,
        args.self_name,
        set(args.allow_skip),
        set(args.exclude_workflows),
        args.bound,
        now_dt,
        set(args.ignore_checks),
        pull_request=args.pull_request,
    )


def report_error(args: argparse.Namespace, description: str) -> int:
    """Make one best-effort attempt to invalidate an earlier success, then fail."""
    print(f"::error::{description}", file=sys.stderr)
    if args.post_status:
        try:
            post_status(
                args.repo,
                args.ref,
                "pending",
                args.self_name,
                _truncate(description),
                args.target_url,
                args.fetch_timeout,
            )
        except FetchError as exc:
            print(f"::error::post status failed: {exc}", file=sys.stderr)
    return 1


def run_once(args: argparse.Namespace) -> int:
    """Evaluate required checks once and optionally post the commit status."""
    try:
        wf_runs = fetch_workflow_runs(args.repo, args.ref, args.fetch_timeout)
        check_runs = fetch(args.repo, args.ref, args.fetch_timeout)
        state, description = decision_for_args(args, check_runs, wf_runs)
        if args.only_if_pending:
            previous = latest_status(args.repo, args.ref, args.self_name, args.fetch_timeout)
            if is_duplicate_status(previous, state, description):
                print(f"{args.ref}: {args.self_name} already settled as {state}; skipping post")
                return 0
    except (FetchError, ValueError, KeyError) as exc:
        return report_error(args, f"evaluation failed: {exc}")
    print(f"{state}: {description}")
    if args.post_status:
        try:
            post_status(
                args.repo,
                args.ref,
                state,
                args.self_name,
                description,
                args.target_url,
                args.fetch_timeout,
            )
        except FetchError as exc:
            return report_error(args, f"post status failed: {exc}")
    return 0


def polling_caller(repo: str, current: list[dict]) -> str:
    """Identify a workflow that would wait for its own polling step to finish."""
    run_id = os.environ.get("GITHUB_RUN_ID")
    if not run_id or os.environ.get("GITHUB_REPOSITORY", "").casefold() != repo.casefold():
        return ""
    for run in current:
        if str(run.get("id")) == run_id and run.get("status") != "completed":
            path = run.get("path")
            return f"polling its own run {run_id} requires --exclude-workflow {path or '<workflow path>'}"
    return ""


def wait(args: argparse.Namespace) -> tuple[list[dict] | None, str]:
    """Poll until two consecutive polls see the same app, suite and check identities and none pending.

    Return runs and any gate failure, or (None, reason) at the deadline.
    """
    deadline = time.monotonic() + args.timeout
    # A bound on the loop as well as the clock: a poll takes at least one second.
    polls = max(2, args.timeout // max(1, args.interval) + 1)
    settled: set[tuple[int | None, str, int | None]] | None = None
    reason = "no poll completed"
    for _ in range(polls):
        remaining = deadline - time.monotonic()
        try:
            checks = fetch(args.repo, args.ref, max(1.0, min(args.fetch_timeout, remaining)))
            budget = min(args.fetch_timeout, deadline - time.monotonic())
            if budget <= 0:
                if unfinished := pending(checks):
                    return None, f"still pending: {', '.join(unfinished)}"
                return None, "no time left to verify active suites"
            workflows = fetch_workflow_runs(args.repo, args.ref, budget)
            current = latest_workflows(workflows, set(args.exclude_workflows))
            if problem := polling_caller(args.repo, current):
                return [], problem
            runs = active_runs(
                checks,
                workflows,
                set(args.exclude_workflows),
                {args.self_name, *args.ignore_checks},
            )
        except (FetchError, ValueError, KeyError) as exc:
            reason = f"{type(exc).__name__}: {exc}"
            print(f"poll failed: {reason}", flush=True)
            settled = None
            if not _sleep_until(deadline, args.interval):
                break
            continue
        waiting = pending(runs)
        waiting.extend(r["name"] for r in current if r.get("status") != "completed")
        names = {check_key(r) for r in runs}
        if not waiting and names == settled:
            state, message = decision_for_args(args, checks, workflows)
            if state != "pending":
                return runs, "" if state == "success" else message
            reason = f"still pending: {message}"
            print(message, flush=True)
            if not _sleep_until(deadline, args.interval):
                break
            continue
        if waiting:
            print(f"waiting on {len(waiting)}: {', '.join(waiting)}", flush=True)
        else:
            print(f"nothing pending among {len(names)} check runs; polling once more", flush=True)
        settled = None if waiting else names
        reason = f"still pending: {', '.join(waiting)}" if waiting else "check names still changing"
        if not _sleep_until(deadline, args.interval):
            break
    return None, reason


def _sleep_until(deadline: float, interval: int) -> bool:
    """Sleep one interval, or less when the deadline comes first; False once it has passed."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    time.sleep(min(interval, remaining))
    return time.monotonic() < deadline


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--self", dest="self_name", required=True)
    parser.add_argument("--allow-skip", action="append", default=[])
    parser.add_argument("--interval", type=int, default=20)
    parser.add_argument("--timeout", type=int, default=1500)
    parser.add_argument("--fetch-timeout", type=int, default=60)
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--pull-request",
        action=argparse.BooleanOptionalAction,
        help="Whether both review apps must report (default: when a pull_request run exists).",
    )
    parser.add_argument("--bound", type=int, default=19800)
    parser.add_argument(
        "--exclude-workflow",
        dest="exclude_workflows",
        action="append",
        default=[],
        help="Workflow path to omit. Required when polling from that workflow on the target commit.",
    )
    parser.add_argument("--ignore-check", dest="ignore_checks", action="append", default=[])
    parser.add_argument("--now", default=None)
    parser.add_argument("--post-status", action="store_true")
    parser.add_argument("--target-url", default="")
    parser.add_argument("--only-if-pending", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.once:
        return run_once(args)
    runs, reason = wait(args)
    if runs is None:
        print(f"::error::deadline of {args.timeout}s passed; {reason}", file=sys.stderr)
        return 1
    for run in sorted(runs, key=lambda r: r["name"]):
        print(f"{run['name']}: {run['conclusion']}")
    if reason:
        print(f"::error::{reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
