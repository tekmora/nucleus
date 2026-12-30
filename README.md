# nucleus

Nucleus builds Linux kernels from pinned upstream sources and packages them for Debian systems.

[![CI](https://github.com/tekmora/nucleus/actions/workflows/ci.yml/badge.svg)](https://github.com/tekmora/nucleus/actions/workflows/ci.yml)
[![License: EUPL-1.2](https://img.shields.io/badge/license-EUPL--1.2-blue.svg)](LICENSE)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/15665/badge)](https://www.bestpractices.dev/projects/15665)

![A glowing kernel in an assembly cradle](docs/assets/brand/readme.png)

[Download kernels](https://github.com/tekmora/nucleus/releases) · [Verify and install](docs/install.md) · [Build guide](https://tekmora.github.io/nucleus/)

## Preview a build

From a Linux shell with Bash, Git, Python 3.12 or newer and GNU Coreutils (including `nproc`), preview the mainstream x86-64 build without compiling a kernel.

```bash
git clone https://github.com/tekmora/nucleus.git
cd nucleus
./scripts/build_kernel.sh --stream=mainstream --arch=x86_64 --dry-run
```

The plan shows the kernel version from [versions.json](versions.json), the selected configuration and the packaging steps.

## Install a release

Choose a [kernel release](https://github.com/tekmora/nucleus/releases) tagged `v<version>-<stream>-lusoris<N>`. Tags starting with `nucleus-v` contain tooling, not kernel packages.

Run this from the checkout above and replace `<release-tag>` with the selected tag. The script looks up which workflow signed that tag, so the same commands work for every release:

```bash
TAG="<release-tag>"
SIGNER="$(python3 scripts/release_signer_identity.py --repo tekmora/nucleus --tag "$TAG")"
gh release download "$TAG" -R tekmora/nucleus --dir "release-$TAG"
cd "release-$TAG"
cosign verify-blob --bundle SHA256SUMS.bundle \
  --certificate-identity "$SIGNER" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  SHA256SUMS
sha256sum -c SHA256SUMS
```

Stop if any check fails. On an amd64 Debian or Ubuntu host, install only the verified image and headers with `sudo dpkg -i linux-image-*.deb linux-headers-*.deb`.

The [installation guide](docs/install.md) covers provenance checks and the limits of a release. For a custom kernel, see the [packaging guide](docs/packaging.md) and [patch series](docs/patches.md).

Nucleus (NOO-klee-us) is Latin for the kernel of a nut. The project builds kernels from [Linux](https://www.kernel.org/) for consumers including [Imago](https://github.com/tekmora/imago) and [Aegis OS](https://github.com/tekmora/Aegis-OS).

## Repository Governance

<!-- praetor:readme-governance:start -->
[![HISS Adopted][praetor-hiss-badge]][praetor-hiss-agents]
[![Documentation Governance][praetor-docs-badge]][praetor-docs-runs]

Praetor manages this repository's declared governance policy. This managed
block records adoption state; it is not a verification certificate.

**Verification**: `make verify-all` runs the repository's configured
verification cascade.

**HISS Audit**: `praetorctl audit` enforces policy, generated-surface
integrity, and the debt ratchet.

**Context Sync**: `praetorctl compile-context --verify` verifies every
generated agent context against `AGENTS.md`.

**Documentation**: `make docs-lint` enforces locked Markdown style and the
private scratch-link policy.

**Debt Baseline**: `.standards-baseline.json` anchors the debt ratchet at
0 recorded infractions; audit forbids growth.

[praetor-hiss-badge]: https://img.shields.io/badge/Standards-HISS%20Adopted-blue
[praetor-hiss-agents]: https://github.com/tekmora/nucleus/blob/HEAD/AGENTS.md
[praetor-docs-badge]: https://github.com/tekmora/nucleus/actions/workflows/praetor-docs.yml/badge.svg
[praetor-docs-runs]: https://github.com/tekmora/nucleus/actions/workflows/praetor-docs.yml
<!-- praetor:readme-governance:end -->

Governance recipes (pinned by `PRAETOR_REF` in `.github/workflows/ci.yml`; details in [Repository Governance](docs/repository-governance.md)):

```bash
make context                                           # Recompile vendor context files from AGENTS.md
make ruleset                                           # Re-render .github/rulesets/main.json locally
make governance-check PRAETOR_SRC=<praetor-checkout>   # Run the CI praetor catalog & policy checks
```

---

## License & Copyright

Copyright &copy; 2026 The Lusoris Authors.

From version 0.3.0 onward, `tekmora/nucleus` is licensed under the [European Union Public Licence 1.2](LICENSE) (`EUPL-1.2`). Versions up to and including 0.2.x were released under the Apache License 2.0 and retain that licence.

| Path / Scope | Licence |
| :--- | :--- |
| Build scripts, workflows, configuration, and tests | `EUPL-1.2` |
| Documentation text (`README.md`, root policy documents, `docs/`) | `CC-BY-SA-4.0` |
| Brand artwork (`docs/assets/brand/*.png`), rendered by the Plurano design system | `EUPL-1.2` |
| Code of Conduct (`CODE_OF_CONDUCT.md`, `docs/community/code-of-conduct.md`), adapted from Contributor Covenant 2.1 | `CC-BY-4.0` |
| Kernel patches under `patches/` (default kernel patch scope) | `GPL-2.0-only` |
| Google BBRv3 patch series under `patches/bbr3/` (Google LLC and the Linux kernel authors) | `GPL-2.0-only AND (GPL-2.0-only OR BSD-3-Clause)` |
| Public signing keys under `keys/*.asc` | `CC0-1.0` |
| Downstream requirement fixtures under `tests/fixtures/kernel-requirement/` and `fuzz/corpus/` | Source repository terms declared in [`REUSE.toml`](REUSE.toml) |
| Vendored figure engine `interfig` (`tools/figures/third_party/interfig/upstream/`, Vectorize AI, Inc.) | `MIT` |

Repository tooling versions (`VERSION`, tagged `nucleus-v<X.Y.Z>`) are tracked separately from kernel release tags (`v<version>-<stream>-lusoris<N>`), and compiled Linux kernel packages remain under the kernel's `GPL-2.0-only`. [`REUSE.toml`](REUSE.toml) and `LICENSES/` cover every tracked file (`reuse lint`).
