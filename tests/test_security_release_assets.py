# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""The security policy names the assets the release workflow publishes and checksums."""

import re
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
PUBLISH_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "publish-release.yml"
CHECKSUM_SCRIPT = REPO_ROOT / "scripts" / "publish_release.sh"
POLICIES = ("SECURITY.md", "docs/community/security.md")
UKI_GLOB = "*-uki.efi"
COVERED = re.compile(r"The signed `SHA256SUMS` file covers (?P<files>.*)")
UKI_DENIAL = re.compile(
    r"no (?:release )?workflow publishes (?:an? |any )?(?:UKI|Unified Kernel Image)|covers no UKI",
    re.IGNORECASE,
)


def published_globs(workflow: str) -> set[str]:
    """Asset globs of the step that creates the GitHub Release."""
    steps = yaml.safe_load(workflow)["jobs"]["publish"]["steps"]
    lists = [step["with"]["files"] for step in steps if "files" in step.get("with", {})]
    assert len(lists) == 1, "publish-release.yml must have exactly one release asset list"
    return {line.strip().removeprefix("output/") for line in lists[0].splitlines() if line.strip()}


def checksummed_globs(script: str) -> set[str]:
    """Globs publish_release.sh accepts into SHA256SUMS."""
    match = re.search(r"^publishable\(\) \{\n\s*case \"\$1\" in\n\s*(.+?)\) return 0", script, re.M)
    assert match, "publish_release.sh must keep its publishable() pattern list"
    return {glob.strip() for glob in match[1].split("|")}


def policy_errors(text: str, published: set[str], checksummed: set[str]) -> list[str]:
    """Differences between the policy's covered-files sentence and the release."""
    sentence = COVERED.search(text)
    if sentence is None:
        return ["no sentence says what the signed SHA256SUMS covers"]
    names = re.findall(r"`([^`]+)`", sentence["files"])
    globs = sorted(published & checksummed)
    errors = [
        f"covered asset {glob} is not named"
        for glob in globs
        if not any(fnmatchcase(name, glob) for name in names)
    ]
    errors += [
        f"{name} is named as covered but is not a checksummed release asset"
        for name in names
        if not any(fnmatchcase(name, glob) for glob in globs)
    ]
    if UKI_GLOB in published and UKI_DENIAL.search(text):
        errors.append("the text denies the published UKI")
    if UKI_GLOB in published and "not signed for Secure Boot" not in text:
        errors.append("the text does not say the UKI is not signed for Secure Boot")
    return errors


@pytest.fixture(name="release")
def _release() -> tuple[set[str], set[str]]:
    return (
        published_globs(PUBLISH_WORKFLOW.read_text(encoding="utf-8")),
        checksummed_globs(CHECKSUM_SCRIPT.read_text(encoding="utf-8")),
    )


@pytest.mark.parametrize("policy", POLICIES)
def test_policy_matches_the_release(policy, release):
    assert policy_errors((REPO_ROOT / policy).read_text(encoding="utf-8"), *release) == []


@pytest.mark.parametrize(
    "old",
    [
        "no release workflow publishes a UKI, so the signature over `SHA256SUMS` covers no UKI.",
        "no release workflow publishes UKI binaries.",
    ],
)
def test_the_old_sentence_is_refused(old, release):
    text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert policy_errors(f"{text}\n{old}\n", *release) == ["the text denies the published UKI"]


def test_an_unnamed_covered_asset_is_refused(release):
    text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    planted = text.replace("`linux-<stream>-<version>-uki.efi`", "a boot image")
    assert planted != text
    assert policy_errors(planted, *release) == ["covered asset *-uki.efi is not named"]


def test_a_text_that_outlives_the_asset_is_refused(release):
    published, checksummed = release
    text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    errors = policy_errors(text, published - {UKI_GLOB}, checksummed)
    assert errors == [
        "linux-<stream>-<version>-uki.efi is named as covered but is not a checksummed release asset"
    ]
