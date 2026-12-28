# nucleus

Nucleus builds Linux kernels from pinned upstream sources and packages them for Debian systems.

![A glowing kernel in an assembly cradle](assets/brand/hero.png)

*nucleus* (`/ˈnjuː.kli.əs/`, from Latin *nucleus*, "kernel" or inner core of a nut) decouples kernel compilation and verification from OS image assembly in [`imago`](https://github.com/tekmora/imago) (`/ɪˈmɑː.ɡoʊ/`, Latin *imāgō*, "image"). Every upstream archive or tag, patch series, architecture target, and out-of-tree module check comes from one manifest, [`versions.json`](https://github.com/tekmora/nucleus/blob/main/versions.json).

---

## 1. Where to Start

Pick the path that matches your task:

| Goal | Start Here | What You Get |
| :--- | :--- | :--- |
| **Download, verify & install a kernel** | [Verify & Install a Release](install.md) | Cosign bundle & SLSA Build Level 3 verification, `SHA256SUMS` check, and `dpkg -i` on `x86_64` Debian/Ubuntu hosts ([GitHub Releases](https://github.com/tekmora/nucleus/releases)) |
| **Inspect or build a kernel locally** | [First Result](#2-first-result-zero-setup-dry-run) · [Build & Contributor Runbook](onboarding.md) | Instant `--dry-run` build plan in any Linux checkout, Ubuntu 26.04 toolchain setup, full `bindeb-pkg` compile, and QEMU boot smoke |
| **Choose a kernel stream or inspect KConfig** | [Kernel Streams & Config](streams.md) · [Curated Patch Queue](patches.md) | Pin rules, fragment layering, survival & required-claim checks, Google BBRv3 patch series, and downstream consumer bindings |
| **Understand packages, UKIs & signing** | [Packaging & Delivery](packaging.md) · [Principles & Contracts](principles.md) | Reproducible environment controls, post-build module signing, `dpkg-deb` artifact gate, `systemd-ukify` PE validation, and release manifests |
| **Configure GPU, ISA, or security options** | [Multi-Arch Strategy](hardware/architectures.md) · [KSPP Baseline](security/kspp-baseline.md) | `x86_64` / `arm64` / `riscv64` settings, [AMD ROCm 10](hardware/amd-rocm.md), [Intel Xe2](hardware/intel-xe2.md), [NVIDIA Blackwell](hardware/nvidia-blackwell.md), [CIS L2](security/cis-l2.md), and [eBPF & sched-ext](security/ebpf-sched-ext.md) |
| **Review decisions & contribute** | [ADR Overview](adr/README.md) · [Contributing](community/contributing.md) | Accepted Architecture Decision Records (ADR-0001 to ADR-0016), [Repository Governance](repository-governance.md), and [Security Policy](community/security.md) |

---

## 2. First Result (Zero-Setup Dry Run)

In a Linux checkout of [`tekmora/nucleus`](https://github.com/tekmora/nucleus) with Bash, Python 3.12 or newer and GNU Coreutils (including `nproc`), inspect the complete build, module-signing, and artifact-gate plan without root privileges, network fetches, or kernel compilation:

```bash
git clone https://github.com/tekmora/nucleus.git
cd nucleus
./scripts/build_kernel.sh --stream=mainstream --arch=x86_64 --dry-run
```

`scripts/build_kernel.sh --dry-run` queries [`versions.json`](https://github.com/tekmora/nucleus/blob/main/versions.json) and prints the exact commands for source verification (`scripts/fetch-kernel-source.sh`), patch application (`scripts/check_patches_apply.py`), KConfig resolution (`scripts/merge-config.sh`), `make bindeb-pkg` with `LOCALVERSION=-lusoris1-mainstream`, post-build module signing (`scripts/sign_kernel_modules.py`), and artifact gating (`scripts/check_kernel_artifacts.py`).

You can also validate the layered KConfig fragments or check the committed downstream requirement documents offline:

```bash
# Dry-run KConfig fragment merge (writes no output file)
make merge-config ARCH=x86_64 STREAM=realtime DRY_RUN=true

# Check committed imago and Aegis-OS requirement fixtures against declared fragments
python3 scripts/verify_kernel_requirement.py \
  --requirement imago=tests/fixtures/kernel-requirement/imago.json \
  --requirement aegis-os=tests/fixtures/kernel-requirement/aegis-os.json
```

---

## 3. How the Build & Release Pipeline Works

Instead of compiling kernels inside VM image builders, `nucleus` runs a dedicated verification and packaging pipeline:

```mermaid
sequenceDiagram
    autonumber
    participant SRC as kernel.org & google/bbr
    participant NUC as tekmora/nucleus (CI & Release Build)
    participant GH as GitHub Releases
    participant CON as Downstream (imago & Aegis-OS)

    SRC->>NUC: Fetch tarball/tag & verify OpenPGP signature + SHA-256 / commit
    NUC->>NUC: Apply patches/bbr3 & resolve layered kconfig (survival + required-config checks)
    NUC->>NUC: make bindeb-pkg + post-build module signing (sign_kernel_modules.py)
    NUC->>NUC: Artifact gate (dpkg-deb + kernel header) & QEMU TCG boot smoke
    NUC->>NUC: Stage unsigned x86_64 UKI (.efi), Syft SBOMs, SLSA L3 provenance & Cosign bundle
    NUC->>GH: Publish x86_64 .deb packages, vmlinuz, .config, UKI, SHA256SUMS & manifest
    NUC->>CON: repository_dispatch (kernel_release_published)
    CON->>GH: Verify Cosign bundle & SHA256SUMS before consuming packages
```

- **Build Matrix (`.github/workflows/build-matrix.yml`)**: Compiles all 4 streams across `x86_64` (native), `arm64` (native on `ubuntu-24.04-arm`), and `riscv64` (cross-compiled), gates every package, boots every kernel under QEMU TCG, checks `ukify` UKI synthesis on `x86_64` and `arm64`, verifies byte-for-byte reproducibility of `mainstream`/`x86_64` with a shared `--module-key`, and compiles out-of-tree OpenZFS and NVIDIA open GPU kernel modules against the built `x86_64` headers.
- **Release Pipeline (`.github/workflows/publish-release.yml` + `.github/workflows/release-build.yml`)**: Triggered by tags matching `v<version>-<stream>-lusoris<N>`. Builds and boots the `x86_64` stream in a read-only checkout mount without credentials, stages `linux-<stream>-<version>-uki.efi` via `scripts/stage_release_uki.sh`, attests SLSA Build Level 3 provenance, signs `SHA256SUMS` keyless with Cosign, writes `kernel-<stream>.manifest.json`, and verifies the published release in `.github/workflows/supply-chain.yml`.

---

## 4. Kernel Release Streams

All stream versions, source URLs, cryptographic digests, and accepted OpenPGP signers live in [`versions.json`](https://github.com/tekmora/nucleus/blob/main/versions.json) ([Kernel Streams & Config](streams.md)):

| Stream | Pinned Linux Version | Upstream Track | Target Workloads | Hardware & Out-of-Tree Module Coverage | Key Kernel Features |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`bleeding`** | `7.3-rc7` | Mainline RC (signed git tag) | Next-generation GPU & eBPF testbeds | NVIDIA Blackwell B200 / RTX 5090 open modules (`615.78.08`) checked in CI ([packaging 5.7](packaging.md#57-nvidia-open-gpu-kernel-modules-build-githubworkflowsnvidia-open-moduleyml)), Intel Xe2 (`xe`), AMD ROCm (`amdgpu` + `HSA_AMD`) on `x86_64` | `sched-ext`, CXL 3.0, BBRv1 default + BBRv3 (`tcp_bbr3`) module |
| **`mainstream`** | `7.2.11` | Stable (signed tarball) | Production container & virtualization hosts | Intel Arc Battlemage Xe2 (`xe`) and AMD Radeon ROCm (`amdgpu` + `HSA_AMD`) on `x86_64`; NVIDIA open modules and OpenZFS (`2.4.4`) checked in CI | BBRv1 default + BBRv3 module, `mq-deadline`, `sched-ext`, BTF |
| **`lts`** | `6.18.58` | Longterm (signed tarball) | Kubernetes clusters & ZFS storage nodes | OpenZFS (`2.4.4`) module build checked in CI ([packaging 5.6](packaging.md#56-openzfs-module-build-githubworkflowsopenzfs-moduleyml)), Intel Xe2 (`xe`) and AMD ROCm on `x86_64` | Longterm ABI stability, BBRv1 default (no `bbr3` series on 6.18), `sched-ext` |
| **`realtime`** | `7.2.11` | Stable + in-tree `PREEMPT_RT` | Low-jitter microVMs, edge gateways, game/audio hosts | `Aegis-OS` consumer stream; OpenZFS checked in CI; Intel Xe2 and AMD ROCm on `x86_64` | `CONFIG_PREEMPT_RT=y`, `CONFIG_HZ_1000=y`, BBRv1 + BBRv3 (no legacy `xtables` raw table) |

!!! note "User-Space Runtimes"
    oneAPI Level Zero (`intel/compute-runtime`), ROCm user-space libraries, and CUDA user-space toolkits run above the kernel uAPI and are packaged by downstream OS images, not by `nucleus`.

---

## 5. Local Build & Verification Recipes

To download, verify, and install prebuilt `x86_64` packages instead of compiling locally, follow [Verify & Install a Release](install.md).

### Inspect Configured Streams

Validate `versions.json` against `versions.schema.json` and list the active stream definitions:

```bash
make lint-manifest
python3 scripts/versions_query.py list streams
```

### Compile Debian Kernel Packages

On an Ubuntu 26.04 host, install the build tools with `sudo ./scripts/install-build-toolchain.sh --with-qemu`. In the same environment, run `make build-kernel` with `DRY_RUN=false` (`DRY_RUN` defaults to `true` in the `Makefile`):

```bash
# Dry-run plan only (writes nothing)
make build-kernel STREAM=mainstream ARCH=x86_64 DRY_RUN=true

# Full compile on all host cores (--jobs defaults to nproc)
make build-kernel STREAM=mainstream ARCH=x86_64 DRY_RUN=false
```

Native builds (`x86_64` on `x86_64`, `arm64` on `arm64`) stage three packages plus the extracted kernel and config in `output/<stream>-<arch>/`:

- `linux-image-<kernelrelease>_<debian_version>-lusoris<N>_<debian_arch>.deb`
- `linux-headers-<kernelrelease>_<debian_version>-lusoris<N>_<debian_arch>.deb`
- `linux-libc-dev_<debian_version>-lusoris<N>_<debian_arch>.deb`
- `vmlinuz-<kernelrelease>` and `kernel-<stream>-<arch>.config`

Cross builds (such as `riscv64` compiled on `x86_64`) add `pkg.linux-upstream.nokernelheaders` and omit `linux-headers-*` ([Packaging & Delivery](packaging.md#23-debug-symbols-headers-and-cross-builds)).

### Boot Smoke Test Under QEMU

Boot a compiled kernel with a static `/init` under QEMU TCG (`scripts/boot_smoke.py`):

```bash
python3 scripts/boot_smoke.py \
  --arch=x86_64 \
  --kernel=output/mainstream-x86_64/vmlinuz-7.2.11-lusoris1-mainstream \
  --kernelrelease=7.2.11-lusoris1-mainstream
```

### Synthesize a Unified Kernel Image (UKI)

Wrap a compiled kernel into an unsigned UEFI PE binary with `systemd-ukify` and verify its PE headers and section table with `scripts/check_uki.py` ([Packaging section 3](packaging.md#3-unified-kernel-images-uki-via-systemd-ukify)):

```bash
# Simulation only: writes output/mainstream-x86_64-dry-run/BOOTX64.EFI.simulated.txt, never a .efi
./scripts/package-uki.sh --stream=mainstream --arch=x86_64 --dry-run

# Production UKI synthesis (requires built vmlinuz, systemd-ukify, and systemd-boot-efi)
./scripts/package-uki.sh --stream=mainstream --arch=x86_64 --vmlinuz=<path> [--initrd=<path>]
```

### Run Local Quality Gates

Install ShellCheck, shfmt and actionlint on the host. Use Python 3.12 or newer with virtual environment support. On Debian or Ubuntu, install `python3-venv` for the system interpreter. From the repository root, create a virtual environment with its own pip and install the pinned tools.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r requirements-test.txt
make lint
make test
make docs-build
```

---

## 6. Current Limits & Caveats

- **`x86_64`-only published releases**: `arm64` and `riscv64` kernels are compiled, gated, and QEMU-booted in `.github/workflows/build-matrix.yml`, but GitHub Releases currently publish `x86_64` (`amd64`) assets only because `imago.nucleus.kernel-artifact.v1` carries no architecture field.
- **No APT repository**: Packages are distributed exclusively as signed GitHub Release assets ([ADR-0014](adr/0014-github-release-assets-as-the-debian-channel.md)).
- **Unsigned UEFI Secure Boot & planned OCI push**: The release `x86_64` UKI (`linux-<stream>-<version>-uki.efi`) and `vmlinuz` are unsigned for Secure Boot (`sbsign` and TPM 2.0 PCR 11 `--measure` are not wired yet), and pushing UKIs to GHCR as OCI artifacts is planned rather than active ([Packaging section 5.2](packaging.md#52-oci-registry-distribution-uki-artifacts)).
- **Per-build ephemeral module key on releases**: Kernel modules are signed after packaging ([ADR-0016](adr/0016-module-signing-after-the-build.md)). Builds sharing `--module-key` are byte-for-byte reproducible, while published releases delete their ephemeral key after signing and cannot be rebuilt to identical bytes.
- **Host post-install hooks**: Package installation delegates initramfs and boot-entry creation to the host's `/etc/kernel/postinst.d` and `/usr/share/kernel/postinst.d` hooks ([Verify & Install](install.md#4-install)).

---

## 7. Upstream & Sister Projects

- **Upstream Kernel & Patches**: [The Linux Kernel Archives (`kernel.org`)](https://www.kernel.org/) · [Linus Torvalds's mainline tree](https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git) · [Google BBR (`google/bbr`)](https://github.com/google/bbr)
- **Verified Out-of-Tree Modules**: [OpenZFS (`openzfs/zfs`)](https://github.com/openzfs/zfs) · [NVIDIA Open GPU Kernel Modules (`NVIDIA/open-gpu-kernel-modules`)](https://github.com/NVIDIA/open-gpu-kernel-modules)
- **Hardening & Packaging Standards**: [Kernel Self-Protection Project (KSPP)](https://kspp.github.io/) · [UAPI Group Unified Kernel Image Specification](https://uapi-group.org/specifications/specs/unified_kernel_image/)
- **Downstream Consumers**: [`imago`](https://github.com/tekmora/imago) · [`Aegis-OS`](https://github.com/tekmora/Aegis-OS)
