"""Test suite for documentation portal integrity and mkdocs navigation."""

import fnmatch
import json
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


class MkDocsYamlLoader(yaml.SafeLoader):
    pass


MkDocsYamlLoader.add_multi_constructor("!python/name:", lambda loader, suffix, node: None)
MkDocsYamlLoader.add_multi_constructor(
    "tag:yaml.org,2002:python/name:", lambda loader, suffix, node: None
)


def _load_mkdocs_config():
    mkdocs_file = REPO_ROOT / "mkdocs.yml"
    with open(mkdocs_file, encoding="utf-8") as f:
        return yaml.load(f, Loader=MkDocsYamlLoader)


def test_mkdocs_config_exists():
    """Ensure mkdocs.yml exists and has material theme."""
    mkdocs_file = REPO_ROOT / "mkdocs.yml"
    assert mkdocs_file.exists(), "mkdocs.yml must exist"
    config = _load_mkdocs_config()
    assert config.get("theme", {}).get("name") == "material"
    assert config.get("site_name") == "nucleus"


# Upper bound on the entries one mkdocs nav tree may hold; the walk below is iterative
# and bounded (HISS-01, HISS-02), and fails instead of truncating when a tree exceeds it.
MAX_NAV_ENTRIES = 4096


def _extract_nav_paths(nav_item):
    """Return every page path in a mkdocs nav tree, in document order."""
    paths = []
    pending = [nav_item]
    for _ in range(MAX_NAV_ENTRIES):
        if not pending:
            return paths
        item = pending.pop()
        if isinstance(item, str):
            paths.append(item)
        elif isinstance(item, dict):
            pending.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            pending.extend(reversed(item))
    assert not pending, f"mkdocs nav holds more than {MAX_NAV_ENTRIES} entries"
    return paths


def test_extract_nav_paths_keeps_document_order():
    """The iterative nav walk returns the pages of nested sections in document order."""
    nav = [
        "index.md",
        {"Section": ["a.md", {"Sub": ["b.md", "c.md"]}, "d.md"]},
        {"Other": "e.md"},
    ]
    assert _extract_nav_paths(nav) == ["index.md", "a.md", "b.md", "c.md", "d.md", "e.md"]


def test_mkdocs_nav_files_exist():
    """Ensure all markdown files declared in mkdocs.yml navigation exist on disk."""
    config = _load_mkdocs_config()

    nav = config.get("nav", [])
    nav_paths = _extract_nav_paths(nav)
    assert len(nav_paths) >= 15, f"Expected at least 15 documentation pages, found {len(nav_paths)}"

    docs_dir = REPO_ROOT / "docs"
    for rel_path in nav_paths:
        target_file = docs_dir / rel_path
        assert target_file.exists(), f"Document referenced in nav does not exist: {rel_path}"
        assert target_file.stat().st_size > 0, f"Document is empty: {rel_path}"


def test_adr_files_complete():
    """Ensure every ADR carries the proper sections and is indexed and in the navigation."""
    adr_dir = REPO_ROOT / "docs" / "adr"
    index = (adr_dir / "README.md").read_text(encoding="utf-8")
    nav_paths = _extract_nav_paths(_load_mkdocs_config().get("nav", []))
    adrs = sorted(adr_dir.glob("[0-9][0-9][0-9][0-9]-*.md"))
    assert len(adrs) >= 7, "ADR 0001 to 0007 must exist"
    numbers = [adr.name[:4] for adr in adrs]
    assert len(numbers) == len(set(numbers)), "ADR numbers must be unique"
    for adr in adrs:
        content = adr.read_text(encoding="utf-8")
        for section in ("## Status", "## Context", "## Decision", "## Consequences"):
            assert section in content, f"{adr.name} lacks {section}"
        assert f"({adr.name})" in index, f"{adr.name} is missing from docs/adr/README.md"
        assert f"adr/{adr.name}" in nav_paths, f"{adr.name} is missing from mkdocs.yml nav"


def _check_certificate_identity(
    build_workflow: dict, install_content: str, readme_content: str
) -> None:
    signer_identity_raw = None
    for step in build_workflow.get("jobs", {}).get("build", {}).get("steps", []):
        env = step.get("env", {})
        if "SIGNER_IDENTITY" in env:
            signer_identity_raw = env["SIGNER_IDENTITY"]
            break
    assert signer_identity_raw is not None, "SIGNER_IDENTITY missing in release-build.yml"

    m = re.search(
        r"https://github\.com/\$\{\{\s*github\.repository\s*\}\}/([^@]+)@", signer_identity_raw
    )
    assert m is not None, (
        f"Could not parse workflow path from SIGNER_IDENTITY: {signer_identity_raw}"
    )
    expected_workflow_relpath = m.group(1)
    expected_workflow_file = REPO_ROOT / expected_workflow_relpath
    assert expected_workflow_file.exists(), (
        f"Workflow file {expected_workflow_relpath} does not exist"
    )

    signers = json.loads((REPO_ROOT / "release-signers.json").read_text(encoding="utf-8"))
    assert Path(expected_workflow_relpath).name == signers["workflow"]
    for doc_name, doc_text in [("docs/install.md", install_content), ("README.md", readme_content)]:
        assert _signer_is_looked_up(doc_text), f"{doc_name} does not look the signer up"


def _signer_is_looked_up(text: str) -> bool:
    """Whether a page resolves the signer before cosign and never spells an identity out."""
    lookup, command, rest = text.partition("cosign verify-blob")
    resolved = re.search(
        r'SIGNER="\$\(python3 scripts/release_signer_identity\.py --repo tekmora/nucleus --tag ',
        lookup,
    )
    fixed = re.search(r"--certificate-identity[\s\\]+[\"']?https://", text)
    given = re.match(r'[^`]*--certificate-identity "\$SIGNER"', rest)
    return bool(command and resolved and given and not fixed)


def test_a_page_with_a_fixed_signer_identity_is_refused():
    """Planted: a spelled-out identity is wrong for most tags, so no page may carry one."""
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert _signer_is_looked_up(readme)
    fixed = "https://github.com/tekmora/nucleus/.github/workflows/release-build.yml@refs/tags/<tag>"
    assert not _signer_is_looked_up(readme.replace("$SIGNER", fixed))
    assert not _signer_is_looked_up(readme.replace("release_signer_identity.py", "other.py"))
    both = f'{readme}\ncosign verify-blob --certificate-identity "{fixed}"\n'
    assert not _signer_is_looked_up(both)


def _check_oidc_issuer(install_content: str, readme_content: str) -> None:
    expected_issuer = "https://token.actions.githubusercontent.com"
    for doc_name, doc_text in [("docs/install.md", install_content), ("README.md", readme_content)]:
        issuer_match = re.search(r"--certificate-oidc-issuer\s+([^\s\\]+)", doc_text)
        assert issuer_match is not None, f"--certificate-oidc-issuer missing in {doc_name}"
        assert issuer_match.group(1) == expected_issuer, (
            f"OIDC issuer in {doc_name} is '{issuer_match.group(1)}', expected '{expected_issuer}'"
        )


def _check_table_assets_match_publish_globs(workflow: dict, install_content: str) -> None:
    publish_step = None
    for step in workflow.get("jobs", {}).get("publish", {}).get("steps", []):
        if step.get("name") == "Publish to GitHub Release":
            publish_step = step
            break
    assert publish_step is not None, "Publish to GitHub Release step missing in publish-release.yml"
    files_entry = publish_step.get("with", {}).get("files", "")
    globs = [
        line.strip().removeprefix("output/")
        for line in files_entry.strip().splitlines()
        if line.strip()
    ]

    table_assets = re.findall(r"^\|\s*`([^`]+)`\s*\|", install_content, re.MULTILINE)
    assert len(table_assets) == len(set(table_assets)), "Duplicate install asset"
    # Two upload patterns expand to multiple files. A single match would
    # hide a missing package or signature even with full pattern coverage.
    groups = {
        "*.deb": {
            "linux-image-<kernelrelease>_<pkgversion>_amd64.deb",
            "linux-headers-<kernelrelease>_<pkgversion>_amd64.deb",
            "linux-libc-dev_<pkgversion>_amd64.deb",
        },
        "SHA256SUMS*": {"SHA256SUMS", "SHA256SUMS.bundle"},
    }
    for pattern in globs:
        matches = set(fnmatch.filter(table_assets, pattern))
        assert matches, f"Missing from docs/install.md: {pattern}"
        if pattern in groups:
            assert matches == groups[pattern], f"Incomplete asset group: {pattern}"
        else:
            assert len(matches) == 1, f"Unexpected asset group: {pattern}"
    for asset in table_assets:
        matched = any(fnmatch.fnmatch(asset, g) for g in globs)
        assert matched, (
            f"Asset pattern '{asset}' in docs/install.md does not match any 'files:' glob in publish-release.yml: {globs}"
        )


def _check_no_kernel_version_literals(install_content: str, readme_content: str) -> None:
    version_regex = re.compile(r"\d+\.\d+\.\d+|-rc\d+")
    m_install = version_regex.search(install_content)
    assert m_install is None, (
        f"Kernel version literal '{m_install.group(0) if m_install else ''}' found in docs/install.md"
    )

    readme_install_match = re.search(
        r"(###?\s+Install a release.*?)(?=\n###?\s+|\Z)", readme_content, re.DOTALL
    )
    assert readme_install_match is not None, "Install section missing in README.md"
    readme_install_section = readme_install_match.group(1)
    m_readme = version_regex.search(readme_install_section)
    assert m_readme is None, (
        f"Kernel version literal '{m_readme.group(0) if m_readme else ''}' found in README.md install section"
    )


def test_install_page_matches_release_workflow():
    """Ensure docs/install.md and README.md match release workflow signing and publishing contracts."""
    install_file = REPO_ROOT / "docs" / "install.md"
    assert install_file.exists(), "docs/install.md must exist"
    install_content = install_file.read_text(encoding="utf-8")

    readme_file = REPO_ROOT / "README.md"
    assert readme_file.exists(), "README.md must exist"
    readme_content = readme_file.read_text(encoding="utf-8")

    workflow_file = REPO_ROOT / ".github" / "workflows" / "publish-release.yml"
    assert workflow_file.exists(), ".github/workflows/publish-release.yml must exist"
    with open(workflow_file, encoding="utf-8") as f:
        workflow = yaml.load(f, Loader=MkDocsYamlLoader)

    build_workflow_file = REPO_ROOT / ".github" / "workflows" / "release-build.yml"
    assert build_workflow_file.exists(), ".github/workflows/release-build.yml must exist"
    with open(build_workflow_file, encoding="utf-8") as f:
        build_workflow = yaml.load(f, Loader=MkDocsYamlLoader)

    _check_certificate_identity(build_workflow, install_content, readme_content)
    _check_oidc_issuer(install_content, readme_content)
    _check_table_assets_match_publish_globs(workflow, install_content)
    _check_no_kernel_version_literals(install_content, readme_content)


PATH_MENTION_PATTERN = re.compile(
    r'(?<![A-Za-z0-9_/.-])(?:\./)?((?:scripts|kconfig|patches|tests|docker)/[^\s`"\'\)\]>]+|\.github/workflows/[^\s`"\'\)\]>]+\.ya?ml)'
)

ALLOW_LIST_ABSENT_PATHS = [
    (
        "docs/principles.md",
        "kconfig/base.config",
        "document explicitly states there is no kconfig/base.config",
    ),
    (
        "docs/principles.md",
        "scripts/kconfig/merge_config.sh",
        "upstream kernel source tree script invoked by merge-config.sh",
    ),
    (
        "docs/streams.md",
        "scripts/kconfig/merge_config.sh",
        "upstream kernel source tree script invoked by merge-config.sh",
    ),
    (
        "docs/packaging.md",
        "scripts/package/mkdebian",
        "upstream kernel source tree packaging script",
    ),
    (
        "docs/packaging.md",
        "scripts/package/builddeb",
        "upstream kernel source tree packaging script",
    ),
    (
        "docs/patches.md",
        "scripts/checkpatch.pl",
        "upstream kernel source tree coding style checker",
    ),
    (
        "docs/patches.md",
        "patches/common",
        "directory layout declared in documentation while no carried patches exist",
    ),
    (
        "docs/hardware/nvidia-blackwell.md",
        "kconfig/drivers",
        "document explicitly states no kconfig/drivers directory exists",
    ),
]


def test_documented_paths_exist():
    """Ensure documented filesystem and workflow paths in non-ADR docs exist on disk."""
    allow_set = {(doc, path) for doc, path, _ in ALLOW_LIST_ABSENT_PATHS}
    docs_files = [REPO_ROOT / "README.md", REPO_ROOT / "CONTRIBUTING.md"] + sorted(
        [
            p
            for p in (REPO_ROOT / "docs").rglob("*.md")
            if not p.is_relative_to(REPO_ROOT / "docs" / "adr")
        ]
    )

    missing = []
    used = set()
    for doc in docs_files:
        rel_doc = str(doc.relative_to(REPO_ROOT))
        for line_no, line in enumerate(doc.read_text(encoding="utf-8").splitlines(), start=1):
            for match in PATH_MENTION_PATTERN.finditer(line):
                candidate = match.group(1).rstrip(".,;:)\"'`>?]")
                candidate = re.sub(r":\d+(?::\d+)?$", "", candidate)
                if "::" in candidate:
                    candidate = candidate.split("::")[0]
                if "#" in candidate:
                    candidate = candidate.split("#")[0]
                candidate = candidate.rstrip("/")
                if any(char in candidate for char in ("<", "*", "{", "}", ">")):
                    continue
                if (rel_doc, candidate) in allow_set:
                    used.add((rel_doc, candidate))
                    continue
                if not (REPO_ROOT / candidate).exists():
                    missing.append(f"{rel_doc}:{line_no} -> {candidate}")

    assert not missing, "Documented paths do not exist:\n" + "\n".join(missing)
    stale = sorted(allow_set - used)
    assert not stale, f"Allow-list entries that no document needs any more: {stale}"


STREAM_VERSION_PATTERN = re.compile(r"\d+\.\d+(\.\d+|-rc\d+|-rt)")


def test_issue_templates_carry_no_stream_version():
    """Ensure issue templates name streams without carrying stale kernel version numbers."""
    templates = sorted((REPO_ROOT / ".github" / "ISSUE_TEMPLATE").glob("*.yml"))
    assert templates, "Issue templates must exist"

    failures = []
    for tmpl in templates:
        data = yaml.safe_load(tmpl.read_text(encoding="utf-8"))
        for field in data.get("body", []):
            attributes = field.get("attributes", {})
            if STREAM_VERSION_PATTERN.search(str(attributes.get("label", ""))):
                failures.append(
                    f"{tmpl.name}: label '{attributes['label']}' carries version literal"
                )
            for option in attributes.get("options", []):
                label = option if isinstance(option, str) else option.get("label", "")
                if STREAM_VERSION_PATTERN.search(label):
                    failures.append(f"{tmpl.name}: option '{label}' carries version literal")

    assert not failures, "Issue template options carry version literals:\n" + "\n".join(failures)


def test_security_policy_paths_exist():
    """Ensure all workflow and script paths referenced in security documentation exist."""
    security_files = [REPO_ROOT / "SECURITY.md", REPO_ROOT / "docs" / "community" / "security.md"]
    workflow_re = re.compile(r"\.github/workflows/[a-zA-Z0-9_.-]+\.ya?ml")
    script_re = re.compile(r"scripts/[a-zA-Z0-9_.-]+")

    for sec_file in security_files:
        assert sec_file.exists(), f"{sec_file} must exist"
        content = sec_file.read_text(encoding="utf-8")

        for wf_match in workflow_re.findall(content):
            target = REPO_ROOT / wf_match
            assert target.exists(), (
                f"Workflow referenced in {sec_file.name} does not exist: {wf_match}"
            )

        for script_match in script_re.findall(content):
            clean_script = script_match.rstrip(".,;:)\"'")
            target = REPO_ROOT / clean_script
            assert target.exists(), (
                f"Script referenced in {sec_file.name} does not exist: {clean_script}"
            )


def test_security_md_mirrored_in_community():
    """Ensure docs/community/security.md hand-mirrors SECURITY.md except for versions.json link form."""
    root_security = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    comm_security = (REPO_ROOT / "docs" / "community" / "security.md").read_text(encoding="utf-8")

    norm_root = root_security.replace(
        "[`versions.json`](versions.json)",
        "[`versions.json`](https://github.com/tekmora/nucleus/blob/main/versions.json)",
    )
    assert norm_root == comm_security, (
        "docs/community/security.md must mirror SECURITY.md (differing only in versions.json link form)"
    )


_APT_ARCHIVE = re.compile(r"apt\.example\.com|reprepro")
_APT_ALLOWED = {
    "docs/adr/0004-native-debian-and-uki-dual-packaging.md",
    "docs/adr/0014-github-release-assets-as-the-debian-channel.md",
}


def apt_archive_claims(files: dict[str, str]) -> list[str]:
    """Files that name the APT archive ADR-0014 superseded, outside the two records."""
    return sorted(
        name
        for name, text in files.items()
        if name not in _APT_ALLOWED and _APT_ARCHIVE.search(text)
    )


def test_no_document_claims_an_apt_archive():
    """Debian packages are GitHub Release assets; no archive exists (ADR-0014, #116)."""
    files = {
        str(path.relative_to(REPO_ROOT)): path.read_text(encoding="utf-8")
        for pattern in ("**/*.md", ".github/workflows/*.yml")
        for path in REPO_ROOT.glob(pattern)
        if not {".workingdir", ".standards", "node_modules"} & set(path.parts)
    }
    assert apt_archive_claims(files) == []
    planted = {"docs/packaging.md": "Published to apt.example.com via reprepro."}
    assert apt_archive_claims(planted) == ["docs/packaging.md"]


def test_published_uki_is_not_listed_as_missing():
    """The release includes the UKI. Its Secure Boot signature is a separate limitation."""
    guide = (REPO_ROOT / "docs/install.md").read_text(encoding="utf-8")
    (row,) = (line for line in guide.splitlines() if "-uki.efi` |" in line)
    assert "no Secure Boot signature" in row
    limitations = guide.split("## 5. Not Provided Today", 1)[1]
    headings = re.findall(r"^- \*\*([^*]+)\*\*", limitations, re.MULTILINE)
    assert "A Secure Boot signature" in headings
    assert not any(
        re.search(r"\b(?:UKI|Unified Kernel Image)\b", title, re.I) for title in headings
    )


def test_quickstart_prerequisites_and_signer_selection():
    """Both entry points give the supported interpreter before the first command."""
    for name in ("README.md", "docs/index.md"):
        text = (REPO_ROOT / name).read_text()
        before_clone, command, _ = text.partition("git clone")
        assert command and re.search(r"\bGit\b", before_clone)
        assert "Python 3.12 or newer" in before_clone
    guide = (REPO_ROOT / "docs/index.md").read_text()
    assert guide.index("python3 -m venv") < guide.index("python -m pip install --require-hashes")
    security = (REPO_ROOT / "SECURITY.md").read_text()
    assert "release_signer_identity.py --repo tekmora/nucleus" in security
    assert "transfer.tags" in security
    assert "gh attestation verify" in security


def test_navigation_does_not_carry_the_previous_pages_heading():
    """The Install link must not inherit an unrelated home page fragment."""
    features = _load_mkdocs_config()["theme"]["features"]
    assert not {"navigation.instant", "navigation.tracking"}.issubset(features)


def _pinned_module_versions_in(text: str) -> list[str]:
    """The module versions of versions.json that a text repeats."""
    modules = json.loads((REPO_ROOT / "versions.json").read_text(encoding="utf-8"))["modules"]
    versions = [entry["version"] for entry in modules.values()]
    assert len(versions) >= 2
    return [version for version in versions if version in text]


def test_landing_pages_do_not_repeat_module_versions():
    """A module bump changes versions.json only; the landing pages would go stale."""
    for name in ("README.md", "docs/index.md"):
        assert _pinned_module_versions_in((REPO_ROOT / name).read_text(encoding="utf-8")) == []
    modules = json.loads((REPO_ROOT / "versions.json").read_text(encoding="utf-8"))["modules"]
    planted = f"OpenZFS ({modules['openzfs']['version']})"
    assert _pinned_module_versions_in(planted) == [modules["openzfs"]["version"]]


def test_functional_references_name_the_current_owner():
    """The former owner only resolves through a redirect, which a new repository would end."""
    for name in (
        "versions.json",
        ".github/workflows/ci.yml",
        ".github/workflows/publish-release.yml",
        "scripts/notify_downstream.sh",
        "scripts/package-uki.sh",
    ):
        assert "cordanaLLM/" not in (REPO_ROOT / name).read_text(encoding="utf-8"), name
