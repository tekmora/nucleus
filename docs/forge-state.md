# Kernel builds and artifact checks

This repository compiles kernels: four streams for three architectures, each build opened by an
artifact gate before anything is checksummed, and every x86_64 kernel booted under QEMU before it
is kept ([ADR-0009](adr/0009-kernel-compilation-and-artifact-gate.md)). What it does not do
yet is said in the table as plainly as what it does.

| Stage | State |
| :--- | :--- |
| `versions.json` stream and architecture manifest | real: each stream names a signed `source` (a tarball with its `sha256` and signers, or a git tag with its commit and signers); each architecture its `ARCH`, base defconfig and toolchain prefix |
| `scripts/fetch-kernel-source.sh` | real: fetches a stream's source and proves it (pinned `sha256` and `gpgv` over the uncompressed tar, or `git verify-tag` and the pinned commit) against `keys/`, then checks the tree's release; refuses otherwise and leaves no tree behind |
| `kconfig/` fragments and `scripts/merge-config.sh` | real: merges `security-hardened.config`, the architecture fragment, `k8s-node.config`, then `kconfig/streams/<stream>.config` when `--stream` names one; keeps `# CONFIG_X is not set`, refuses non-kconfig lines, writes no timestamp. With `--source-tree` it resolves them against a verified tree (defconfig, the kernel's `merge_config.sh -m`, `olddefconfig`) and refuses when a requested value did not survive (`scripts/kconfig_survival.py`) or when an option `kconfig/required-config.json` claims for the stream is off (`scripts/check_required_config.py`); all twelve legs survive and meet the list |
| `verify-requirements.yml` | real: reads imago's and Aegis-OS's requirement documents at pinned commits and checks each against the declared fragments of the streams it is bound to (first green run 36493866531), then resolves all twelve stream and architecture legs from their verified sources with the survival check, and checks each document against the resolved `.config` of each bound stream on each listed architecture |
| `scripts/build_kernel.sh` production path | real: fetch and verify, resolve, `make bindeb-pkg` with `LOCALVERSION=-lusoris<N>-<stream>` and `KDEB_PKGVERSION=<debian_version>-lusoris<N>` in a fixed environment (`SOURCE_DATE_EPOCH` from the release commit; the `debian/changelog` date is pinned to it by a `date -R` wrapper on the `bindeb-pkg` path), with modules built unsigned against a trusted certificate, then `scripts/sign_kernel_modules.py` signs every module of the image package with the key `--module-key` names or one generated for the build and deleted after it, and records the step (ADR-0016; two builds still differ by that key), record `make -s kernelrelease`, extract `vmlinuz-<kernelrelease>`, run the gate. A release candidate's package version is `7.3~rc7-lusoris1` (dpkg orders it before `7.3`), and its file names spell `~` as `.`, which GitHub and imago require. Built locally for all four streams on x86_64 and for `mainstream` on arm64 and riscv64 (cross); a cross build ships no headers package. Refuses a non-empty output directory, a tree that is not a kernel and a missing tool before writing anything |
| `scripts/build_kernel.sh --dry-run` | real: states the fetch, the resolution, the make command and the expected kernel release; writes nothing |
| `scripts/check_kernel_artifacts.py` | real: the artifact gate. Opens every package with `dpkg-deb`; refuses empty files, strangers, a wrong package name, version or Debian architecture, a missing image or `linux-libc-dev` package, a missing headers package on a native build, a kernel release that is not the stream's, a `vmlinuz` or `/boot/config` that differs from the files beside it, a `dpkg-deb` that fails, and a `vmlinuz` that is not a kernel of that release for that architecture (x86_64: the bzImage setup header's version string; arm64 and riscv64: the decompressed `Image` header and its `Linux version` banner) |
| `scripts/boot_smoke.py` | real: boots an x86_64, arm64, or riscv64 kernel with a static-init initramfs under QEMU (TCG) and requires `Linux version <kernelrelease>` followed by a space and the init's line; arm64 and riscv64 use freestanding inits with raw syscalls |
| `scripts/package-deb.sh` | real: a wrapper over `build_kernel.sh`; **refuses** a production run without `--source-tree` (issue #31) |
| `patches/` | real: the `bbr3` series (BBRv3 from google/bbr, 13 commits pinned under `patches` in `versions.json`) for `bleeding`, `mainstream` and `realtime`; not `lts`, whose 6.18 is not its base. `scripts/check_patches_apply.py` refuses a series that is not its pinned commits in order, an invalid layout, and a patch that does not apply without fuzz on top of the ones before it; `build_kernel.sh` and the `resolve` job apply them with `--apply` before resolving, and the `lts` leg requires a planted binding of the series to `lts` to be refused |
| `scripts/package-uki.sh` | real, unsigned: `ukify` build, then `package-uki.sh` deletes any output that `scripts/check_uki.py` refuses (not a PE with the UKI sections it wires) before it is checksummed; CI builds one from Ubuntu's kernel, `build-matrix.yml` builds one from each leg's nucleus kernel on x86_64 and arm64 as a build check, and `scripts/stage_release_uki.sh` packages the x86_64 UKI for releases; **refuses** without a kernel or `ukify` (issues #21, #199) |
| `scripts/publish_release.sh` | real: `SHA256SUMS` over exactly the files in `OUTPUT_DIR`; **refuses** an empty directory, a zero-byte file, a file that is not a publishable artifact, a directory without a package, and a `sha256sum` failure, writing nothing (issue #31) |
| `publish-release.yml` | real, caller workflow for reusable `release-build.yml`: preflight token check, invokes `release-build.yml` where build, gate, boot, UKI staging (x86_64), SBOMs, SLSA Build Level 3 provenance attestation and keyless cosign signing run in an isolated job, then downloads artifacts, publishes the GitHub Release (including the x86_64 UKI) and dispatches notification to imago. Has released all four streams; the manifest's `kernel.release` is the recorded kernel release, `config_digest` the resolved configuration's digest, `revision` the tag's commit; imago's verifier accepts a release assembled this way locally and refuses one flipped bit |
| `supply-chain.yml` and `scripts/verify-release.sh` | real: after every successful `publish-release` run, and on dispatch for a kernel release tag, downloads the release and verifies it as a consumer does: cosign bundle against the release workflow's identity at the tag (evaluating `scripts/release_signer_identity.py` to accept `publish-release.yml` for the 20 legacy tags and `release-build.yml` for SLSA L3 tags, and the former owner `cordanaLLM/nucleus` for the tags `release-signers.json` lists under `transfer`), `sha256sum --check --strict`, no unlisted asset, the manifest's tag, signer identity and `SHA256SUMS` digest; signs nothing |
| `.github/workflows/build-matrix.yml` | real: 4 streams x 3 architectures in `ubuntu:26.04` (pinned by digest, the one every workflow uses), arm64 natively on `ubuntu-24.04-arm`, riscv64 cross-compiled; disk probe, compiler cache, gate, multi-arch boot smoke, UKI build check on x86_64 and arm64, checksums, and out-of-tree OpenZFS (`Build OpenZFS Module (<stream>)`) and NVIDIA open (`Build NVIDIA Open Module (<stream>)`) module builds against each stream's newly built x86_64 headers package (`scripts/module_stream_matrix.py`, `scripts/check-openzfs-module.sh`, `scripts/check-nvidia-open-module.sh`); job permissions `contents: read`. Run 36507112520 compiled and gated all twelve legs, booted the four x86_64 kernels, and built the arm64 headers packages natively. An earlier run lost a riscv64 leg to a race in the uutils `install -D` that Ubuntu 26.04 ships; the build now uses GNU `install` (`gnuinstall`). Job `reproducibility` builds `mainstream`/x86_64 twice, fresh tree, no compiler cache, one generated `--module-key`; `verify-reproducibility.sh` refuses any byte difference (#77) |
| downstream dispatch to `tekmora/imago` | real on this side: the release workflow sends `kernel_release_published` (stream, version, tag) with a release app token limited to `imago` and contents write, minted once before the build and again before the release is published ([`packaging.md`](packaging.md) section 5.5). Releases up to 2026-10-23 used the personal access token `KERNEL_FORGE_TOKEN`; no release has used the app token yet |

The production path used to `touch` two empty `.deb` files and exit 0, so the matrix
reported success on all twelve legs in under three minutes, and `publish-release` would
have packaged those empty files with sixteen megabytes of `/dev/urandom` named as a UKI,
generated an SBOM for them, and signed the result with cosign. It refused from #19 until the
real build replaced it (issue #18), and the packaging scripts that still fabricated, text files
named `.deb` and an empty `SHA256SUMS`, now refuse too (issue #31): **a forge that cannot
compile must not report that it did.** Do not restore a placeholder to make a build green; the
artifact gate exists so that one cannot pass.

What is not done: the UKI is published for x86_64; on arm64 it is a build check only in `build-matrix.yml`, and on riscv64 none (no runner stub); a release is x86_64 only, because
`imago.nucleus.kernel-artifact.v1` has no architecture field; and `verify_kernel_requirement.py`
checks the module ABI against the build record's kernel release when one is given; `verify-requirements.yml`
builds nothing, so a document that sets `module-abi` fails there.

`scripts/package-uki.sh` had two placeholders of the same class, both removed under
issue #21. It copied `vmlinuz` to a `.efi` name when `ukify` was absent, and it fell
through to its simulation branch whenever `--vmlinuz` was missing, even without
`--dry-run`, writing an `MZ`-prefixed text file named `BOOTX64.EFI` plus a PCR 11
measurement of it. Both now refuse. Simulation happens only on an explicit `--dry-run`,
which writes `<stream>-<arch>-dry-run/<efi name>.simulated.txt`, never a `.efi` or a
checksum, and its `pcr11-measurements.json` carries `"simulated": true`. A production run
removes any image, checksum and measurement an earlier run left at its path. Its `ukify` call was also
wrong: it embedded the cmdline file's path as the kernel command line, and passed an
empty `--initrd=`, on which `ukify` crashes. Whatever `ukify` writes now goes through
`scripts/check_uki.py` (PE headers, machine type, UKI sections, no section the script does
not wire, the command line text) and is deleted by `package-uki.sh`, not checksummed, if
refused. `ukify` runs with `--config=/dev/null`, so a host `ukify.conf` cannot change the
image. The `UKI Real ukify Build` job in `ci.yml` builds a real UKI from Ubuntu's kernel
image on every pull request.

## The contract with imago

`cordanaLLM/imago` consumes what this forge publishes, and verifies it:

- **Inbound**: requirement documents of shape `aegis.p01-nucleus.kernel-requirement.v1`, declared in
  `versions.json` under `downstream.requirements`, each bound to the streams its consumer uses:
  imago's `kernel/requirement.json` to all four, Aegis-OS's `build/kernel-requirement.json` to
  `realtime`. The policy is [ADR-0007](adr/0007-document-driven-kernel-requirements.md).
  - `scripts/fetch-kernel-requirements.sh` reads each document at one commit. A
    `kernel_requirements_updated` dispatch pins its own row to the dispatched commit, and the
    verifier proves the dispatched SHA-256 before parsing and the correlation id before the
    document is used; the other rows are read at the commit their default branch resolves to.
    imago's dispatch workflow has not completed a run yet (its only run, 35072144482, failed at
    job setup), so the weekly schedule and the pull request and push triggers are what exercise
    this gate today.
  - `scripts/verify_kernel_requirement.py` decodes a document the way its owner does (the Rust crate
    `crates/aegis-fabrica-defs` in Aegis-OS), and its owner's published JSON Schema
    (`downstream.requirement_schema` in `versions.json`, ADR-0010); the two divergences ADR-0007
    named closed when Aegis-OS widened `required-by` and refused the array form (Aegis-OS#167).
    Every bound stream must meet `abi.minimum-release` and every
    feature's exact state on every listed architecture; a failure names the correlation id,
    stream, architecture, symbol, `required-by`, required state and observed value. Unbound
    streams are reported, never gating.
  - It checks at two evidence levels. `declared`: the fragments name the symbol. `resolved`: the
    symbol is in the `.config` that `make olddefconfig` produced from the stream's verified source,
    which catches a symbol whose Kconfig dependencies are unmet. The fragments declare the chains
    the requirement symbols need, such as `EXPERT` for `PREEMPT_RT` and `DEBUG_KERNEL` with
    `DEBUG_INFO_DWARF5` for `DEBUG_INFO_BTF`, and say why.
- **Outbound**: `kernel-<stream>.manifest.json`, shape `imago.nucleus.kernel-artifact.v1`, carrying the stream, version, kernel release, config digest, per-artifact digests and sizes, the checksum file, and provenance (tag, revision, cosign bundle, signer identity).
- Imago verifies the cosign bundle over `SHA256SUMS`, then the checksum file digest, then every per-artifact digest, before an image build consumes anything.

That verification passes on whatever is published. It would have passed on empty files,
which is the second reason the production path refuses rather than fabricates.
