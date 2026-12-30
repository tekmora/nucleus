# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""The pre-commit hook and the Makefile must format shell scripts the same way.

With different shfmt flags the two gates contradict each other: a script that passes
`make fmt-check` is rewritten by the hook, and the rewritten script fails `make fmt-check`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
MODES = {"-w", "-d", "-l"}  # what shfmt does with the result, not how it formats


def _style(arguments: list[str]) -> list[str]:
    return sorted(argument for argument in arguments if argument not in MODES)


def makefile_styles(text: str) -> list[list[str]]:
    """The formatting flags of every shfmt call in a Makefile."""
    return [
        _style(call.split())
        for call in re.findall(r"^\t@shfmt (.+) scripts/\*\.sh$", text, re.MULTILINE)
    ]


def hook_styles(text: str) -> list[list[str]]:
    """The formatting flags of every shfmt hook in a pre-commit configuration."""
    hooks = [hook for repo in yaml.safe_load(text)["repos"] for hook in repo["hooks"]]
    return [_style(hook["args"]) for hook in hooks if hook["id"].startswith("shfmt")]


def flag_problems(makefile: str, hooks: str) -> list[str]:
    """Why the two configurations do not format alike; empty when they do."""
    make, hook = makefile_styles(makefile), hook_styles(hooks)
    if len(make) != 2 or len(hook) != 1:
        return [
            f"expected 2 shfmt calls in the Makefile and 1 hook, found {len(make)} and {len(hook)}"
        ]
    return [f"Makefile {style} != pre-commit {hook[0]}" for style in make if style != hook[0]]


def test_the_hook_and_the_makefile_use_the_same_shfmt_flags():
    makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
    hooks = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    assert flag_problems(makefile, hooks) == []


MAKE = (
    "fmt:\n\t@shfmt -w -i 2 -bn -ci scripts/*.sh\ncheck:\n\t@shfmt -d -i 2 -bn -ci scripts/*.sh\n"
)
HOOK = 'repos: [{repo: x, hooks: [{id: shfmt-src, args: ["-w", "-i", "2", "-bn", "-ci"]}]}]'


def test_equal_flags_have_no_problem():
    assert flag_problems(MAKE, HOOK) == []


@pytest.mark.parametrize(
    ("makefile", "hooks"),
    [
        (MAKE, HOOK.replace('"-bn", ', "")),
        (MAKE.replace("-d -i 2 -bn", "-d -i 2"), HOOK),
        ("", HOOK),
        (MAKE, HOOK.replace("shfmt-src", "other")),
    ],
    ids=["hook-lacks-a-flag", "makefile-lacks-a-flag", "no-makefile-call", "no-hook"],
)
def test_planted_differences_are_refused(makefile, hooks):
    assert flag_problems(makefile, hooks)
