# Copyright 2026 The Lusoris Authors
# SPDX-License-Identifier: EUPL-1.2
"""Repository, site and registry identities match current canonical owners.

The repository moved from the maintainer's user account to cordanaLLM and then
to tekmora/nucleus (site https://tekmora.github.io/nucleus/). ADR-0006 continues
to govern the OCI registry namespace and builder image source label until a
superseding ADR updates them.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from process_deadlines import CLI_TIMEOUT

REPO_ROOT = Path(__file__).resolve().parent.parent

# The pre-move identities: the old owner's repositories, site and registry
# namespace, the nucleus repository in owner/name form, and the repository's
# pre-move name. They are built from parts, so this file does not spell them
# out and needs no exemption from its own scan.
_OLD_OWNER = "lusoris"
PRE_MOVE_IDENTITY = re.compile(
    "|".join(
        (
            re.escape(f"github.com/{_OLD_OWNER}/"),
            re.escape(f"{_OLD_OWNER}.github.io"),
            re.escape(f"ghcr.io/{_OLD_OWNER}"),
            rf"(?<![\w/]){_OLD_OWNER}/nucleus\b",
            re.escape(f"{_OLD_OWNER}-kernel-forge"),
        )
    ),
    re.IGNORECASE,
)

# Files that name a pre-move identity on purpose, with the number of lines that
# do. The count keeps the exemption exact: one more such line in these files
# fails the scan as it would anywhere else. ADR-0004 is Accepted and therefore
# immutable; ADR-0006 names the path it supersedes and the patterns scanned for.
HISTORICAL_MENTIONS = {
    "docs/adr/0004-native-debian-and-uki-dual-packaging.md": 2,
    "docs/adr/0006-oci-registry-namespace.md": 4,
}

# Release history. release-please writes it from commit subjects, which quote
# pre-move names such as the one the repository was bootstrapped under, so any
# fixed count would fail the release pull request that adds such an entry.
UNSCANNED = frozenset({"CHANGELOG.md"})

SITE_URL = "https://tekmora.github.io/nucleus/"
REPOSITORY_URL = "https://github.com/tekmora/nucleus"
REPOSITORY_NAME = "tekmora/nucleus"
ADR0006_OCI_SOURCE_URL = "https://github.com/cordanaLLM/nucleus"


# Each identity-bearing setting: its file, a label, a pattern capturing every
# value the file gives it, and the one value allowed. All captured values are
# compared, not only the presence of the canonical one: a second site_url
# below the canonical line would pass a presence check and still publish the
# site under another address.
CANONICAL_VALUES = (
    ("mkdocs.yml", "site_url", r"^site_url:\s*[\"']?([^\"'\s]+)", SITE_URL),
    ("mkdocs.yml", "repo_url", r"^repo_url:\s*[\"']?([^\"'\s]+)", REPOSITORY_URL),
    ("mkdocs.yml", "repo_name", r"^repo_name:\s*[\"']?([^\"'\s]+)", REPOSITORY_NAME),
    (
        "docker/Dockerfile.builder",
        "org.opencontainers.image.source",
        r"org\.opencontainers\.image\.source=[\"']?([^\"'\s]+)",
        ADR0006_OCI_SOURCE_URL,
    ),
    (
        "docs/packaging.md",
        "every ghcr.io reference, cut after its third path segment",
        r"ghcr\.io/([\w.-]+(?:/[\w.-]+){0,2})",
        "cordanallm/nucleus/kernels",
    ),
    (
        "docs/adr/0006-oci-registry-namespace.md",
        "the decided path",
        r"^UKI OCI artifacts are published under `ghcr\.io/([^`]+)`",
        "cordanallm/nucleus/kernels",
    ),
)


def _tracked_files() -> list[str]:
    """Return the repository's tracked paths; fail if git cannot list them."""
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
        timeout=CLI_TIMEOUT,
    )
    return [name for name in result.stdout.decode("utf-8").split("\0") if name]


def _pre_move_lines(text: str) -> list[str]:
    """Return "number: line" for every line of text that names a pre-move identity."""
    return [
        f"{number}: {line.strip()}"
        for number, line in enumerate(text.splitlines(), start=1)
        if PRE_MOVE_IDENTITY.search(line)
    ]


def test_no_pre_move_identity_in_tracked_files() -> None:
    """No tracked file names a pre-move identity beyond its counted historical lines."""
    tracked = _tracked_files()
    assert tracked, "git ls-files returned no tracked files"
    missing = sorted(set(HISTORICAL_MENTIONS) - set(tracked))
    assert not missing, f"Historical records are no longer tracked: {missing}"
    violations = []
    for name in tracked:
        path = REPO_ROOT / name
        if name in UNSCANNED or not path.is_file():
            continue
        hits = _pre_move_lines(path.read_text(encoding="utf-8", errors="ignore"))
        expected = HISTORICAL_MENTIONS.get(name, 0)
        if len(hits) != expected:
            violations.append(f"{name}: {len(hits)} lines, {expected} expected")
            violations.extend(f"  {name}:{hit}" for hit in hits)
    assert not violations, "Pre-move identities found:\n" + "\n".join(violations)


def canonical_identity_mismatches(texts: dict[str, str]) -> list[str]:
    """Compare identity-bearing file texts against CANONICAL_VALUES."""
    mismatches = []
    for name, label, pattern, expected in CANONICAL_VALUES:
        text = texts.get(name, "")
        found = sorted(set(re.findall(pattern, text, re.MULTILINE)))
        if found != [expected]:
            mismatches.append(f"{name} ({label}): found {found}, expected [{expected!r}]")
    return mismatches


def test_identity_bearing_files_name_the_canonical_identity() -> None:
    """Each identity-bearing setting holds the canonical value and no other."""
    unique_files = sorted({name for name, _, _, _ in CANONICAL_VALUES})
    texts = {name: (REPO_ROOT / name).read_text(encoding="utf-8") for name in unique_files}
    mismatches = canonical_identity_mismatches(texts)
    assert not mismatches, "Identity settings differ:\n" + "\n".join(mismatches)


def test_canonical_identity_refuses_stale_or_duplicate_mkdocs_metadata() -> None:
    """Planted stale or duplicate mkdocs.yml identity settings are refused."""
    valid_texts = {
        "mkdocs.yml": (
            f"site_url: {SITE_URL}\nrepo_url: {REPOSITORY_URL}\nrepo_name: {REPOSITORY_NAME}\n"
        ),
        "docker/Dockerfile.builder": f'LABEL org.opencontainers.image.source="{ADR0006_OCI_SOURCE_URL}"\n',
        "docs/packaging.md": "oras push ghcr.io/cordanallm/nucleus/kernels/mainstream-x86_64:1\n",
        "docs/adr/0006-oci-registry-namespace.md": (
            "UKI OCI artifacts are published under `ghcr.io/cordanallm/nucleus/kernels`\n"
        ),
    }
    valid_mismatches = canonical_identity_mismatches(valid_texts)
    assert valid_mismatches == []

    stale_mkdocs = {
        **valid_texts,
        "mkdocs.yml": (
            "site_url: https://cordanallm.github.io/nucleus/\n"
            "repo_url: https://github.com/cordanaLLM/nucleus\n"
            "repo_name: cordanaLLM/nucleus\n"
        ),
    }
    stale_mismatches = canonical_identity_mismatches(stale_mkdocs)
    assert len(stale_mismatches) == 3

    duplicate_site = {
        **valid_texts,
        "mkdocs.yml": (
            f"site_url: {SITE_URL}\n"
            "site_url: https://cordanallm.github.io/nucleus/\n"
            f"repo_url: {REPOSITORY_URL}\n"
            f"repo_name: {REPOSITORY_NAME}\n"
        ),
    }
    dup_mismatches = canonical_identity_mismatches(duplicate_site)
    assert len(dup_mismatches) == 1
    assert "mkdocs.yml (site_url)" in dup_mismatches[0]
