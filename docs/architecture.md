# Build Pipeline Architecture

## Overview

This project builds a systemd-sysext package (`hailo.raw`) containing the Hailo-8 AI accelerator driver for TrueNAS. The sysext is a squashfs image that overlays `/usr/` via overlayfs when activated with `systemd-sysext refresh`.

**Important:** Hailo-8 firmware (`hailo8_fw.bin`) is proprietary and governed by Hailo's EULA, which prohibits redistribution. This project does **not** distribute firmware. Instead, the install script downloads firmware directly from Hailo's servers at install time and injects it into the sysext squashfs before activation.

## Why Not scale-build?

Hailo-8 is **not** in the TrueNAS build manifest. It's a standard out-of-tree kernel module that only needs:
- Kernel headers matching the target TrueNAS kernel
- Standard build toolchain (gcc, make, cmake)
- HailoRT source code

This means we can skip scale-build entirely, reducing build time from ~5-6 hours to ~15-30 minutes.

## Build Pipeline

```
┌──────────────────────────────────────────────────────────────┐
│  Job 1: resolve (ubuntu-latest)                              │
│  Read the version's train from tracked-versions.json:        │
│  ISO URL, pinned runner, train name                          │
├──────────────────────────────────────────────────────────────┤
│  Job 2: build (the train's pinned runner)                    │
│                                                              │
│  1. Download TrueNAS ISO (cached)                            │
│  2. Extract kernel headers from nested squashfs (cached)     │
│  3. Detect real kernel version from headers                  │
│  4. Clone hailort-drivers → build hailo_pci.ko (kernel gcc)  │
│  5. Clone hailort → build libhailort + hailortcli (cached)   │
│  6. Assemble sysext tree (NO firmware, NO depmod)            │
│  7. mksquashfs → hailo.raw (zstd compressed)                 │
├──────────────────────────────────────────────────────────────┤
│  Job 3: release (ubuntu-latest)                              │
│  Publish a pre-release, open its hardware-test issue         │
└──────────────────────────────────────────────────────────────┘
```

### Build Environment

The runner image must match the Debian release of the TrueNAS train being built (the runner's GLIBC must be <= the TrueNAS rootfs's). For example, Debian Bookworm (GLIBC 2.36, TrueNAS 25.10) builds on **ubuntu-22.04** (GLIBC 2.35); Ubuntu 24.04 (GLIBC 2.39) would produce binaries that won't run on a Bookworm-based rootfs. TrueNAS 27 is on Debian Trixie (GLIBC 2.41) and builds on **ubuntu-24.04**.

The kernel module is compiled with the same GCC major version that built the TrueNAS kernel, read from the kernel headers at build time (`include/config/cc-version-text`, else `include/generated/compile.h`, else a fallback to gcc-12). The 6.6 and 6.12 kernels were built with GCC 12, whose `-ftrivial-auto-var-init=zero` GCC 11 (ubuntu-22.04's default) rejects; the 6.18 kernel of TrueNAS 27 needs gcc-13 or newer, because it passes `-fmin-function-alignment`, which gcc-12 rejects. The userspace components (hailortcli, libhailort) are built with the runner's default GCC, which is fine for GLIBC compatibility.

#### Build runner resolution

Each train in `.github/tracked-versions.json` pins its runner (`runner`), and the preview block pins the runner for the current beta/RC. TrueNAS only changes Debian release between majors, so a train's runner never changes. A new major starts as a preview, whose runner a person sets when its first beta builds; when the major ships, the daily check adopts it with that same runner.

Runners used to be resolved from the `GITMANIFEST` TrueNAS published next to each ISO. TrueNAS 27 publishes none, so the pin replaced that lookup.

### Caching Strategy

Three levels of caching minimize build times:

| Cache | Key | Contents | Saves |
| --- | --- | --- | --- |
| TrueNAS ISO | `truenas-iso-{version}` | The ~1.3 GB ISO download | ~2-3 min |
| Kernel headers | `kernel-headers-v3-{version}` | Extracted headers + `.real-kver` | ~3-5 min |
| HailoRT build | `hailort-build-v3-{runner}-{driver_version}` | Compiled libhailort + hailortcli | ~12 min |

Cache keys include version prefixes (e.g., `v3-`) to allow invalidation when the extraction logic changes. The HailoRT key also names the runner, because `libhailort.so` links against the runner's GLIBC.

### Step Detail: Kernel Header Extraction

TrueNAS ISOs have a nested squashfs structure:

```
TrueNAS-SCALE-25.10.2.1.iso
├── live/filesystem.squashfs      ← installer-only (NO kernel headers)
└── TrueNAS-SCALE.update          ← outer squashfs containing:
    └── rootfs.squashfs           ← full rootfs with headers at:
        └── usr/src/linux-headers-truenas-production-amd64/
```

From 27 on (and the 26 betas before it) the ISO is `TrueNAS-<version>.iso` and the outer squashfs is `TrueNAS.update`; the layout inside is the same.

The extraction step:

1. Mounts the ISO
2. Extracts `rootfs.squashfs` from the outer `.update` squashfs (`TrueNAS-SCALE.update`, `TrueNAS.update`, or any other `*.update`)
3. Extracts `usr/src/linux-headers-*` and `lib/modules/*` from the rootfs
4. Selects the production headers (prefers `production` keyword, avoids `debug`)

### Step Detail: Kernel Version Detection

TrueNAS uses non-standard kernel header directory names. The header package is named `linux-headers-truenas-production-amd64`, but the actual kernel version (what `uname -r` returns) is something like `6.12.33-production+truenas`. These must match for the kernel module to load.

The build detects the real kernel version via:

1. **`include/config/kernel.release`** in the headers directory (most reliable)
2. **`/lib/modules/` directory names** from the rootfs (fallback)
3. **Header directory name** (last resort, may not work)

Both `KVER` (header dir name, used for compilation) and `REAL_KVER` (actual kernel version, used for module install path) are tracked separately.

### Step Detail: Kernel Module Build

```bash
cd hailort-drivers/linux/pcie
make CC=$KERNEL_GCC KERNEL_DIR=/path/to/linux-headers-<KVER> all
```

This produces `hailo_pci.ko`. `KERNEL_GCC` is the kernel's GCC version, detected from the headers (see [Build Environment](#build-environment)). Matching it is critical: an older GCC fails on compiler flags baked into the kernel's build config.

### Step Detail: HailoRT Build

```bash
cd hailort
mkdir build && cd build
cmake -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr ..
make -j$(nproc)
```

Produces `libhailort.so` (runtime library) and `hailortcli` (CLI tool).

**CMake wrapper trap:** CMake generates shell wrapper scripts alongside the real ELF binaries in the build directory. The assembly step must check each candidate with `file` to ensure it copies the actual ELF binary, not the wrapper script.

### Step Detail: Sysext Assembly

The assembly step explicitly does **NOT**:

- Include firmware (downloaded at install time)
- Run `depmod` (would overwrite the base system's `modules.dep` via overlayfs, breaking all other kernel modules)

## Sysext Structure

```text
hailo.raw (squashfs, zstd compressed, ~3 MB without firmware)
└── usr/
    ├── lib/
    │   ├── extension-release.d/
    │   │   └── extension-release.hailo    # ID=_any
    │   ├── modules/<REAL_KVER>/
    │   │   └── extra/hailo_pci.ko
    │   ├── hailo/
    │   │   └── hailo-preinit.sh           # PREINIT script (extracted by install.sh)
    │   ├── x86_64-linux-gnu/
    │   │   ├── libhailort.so → libhailort.so.4.x.x
    │   │   └── libhailort.so.4.x.x
    │   ├── systemd/system/
    │   │   ├── hailo-load.service
    │   │   └── multi-user.target.wants/hailo-load.service → ../hailo-load.service
    │   └── udev/rules.d/
    │       └── 51-hailo-udev.rules
    └── bin/
        └── hailortcli
```

After firmware injection at install time, `usr/lib/firmware/hailo/hailo8_fw.bin` is also present.

### extension-release

The file `usr/lib/extension-release.d/extension-release.hailo` contains `ID=_any`, matching the pattern used by TrueNAS's own NVIDIA sysext. This makes the extension compatible regardless of the OS ID string.

### Module Path

The kernel module is placed at `usr/lib/modules/<REAL_KVER>/extra/hailo_pci.ko` where `<REAL_KVER>` is the actual kernel version string (e.g., `6.12.33-production+truenas`), **not** the header package name. On TrueNAS, `/lib` is a symlink to `/usr/lib`, so after sysext merge the module appears at `/lib/modules/<REAL_KVER>/extra/hailo_pci.ko`.

### Module Loading

The `hailo-load.service` uses `insmod` with an absolute path instead of `modprobe`:

```ini
ExecStart=/bin/bash -c '[ -e /sys/module/hailo_pci ] || /sbin/insmod /usr/lib/modules/$(uname -r)/extra/hailo_pci.ko'
```

This is necessary because `/lib/modules/` is on a read-only ZFS dataset on TrueNAS. `depmod` cannot write module dependency files, so `modprobe` cannot find the module. `insmod` bypasses module dependency resolution entirely, loading the `.ko` directly by path.

The `[ -e /sys/module/hailo_pci ]` guard makes the unit idempotent: the PREINIT script normally loads the module before `multi-user.target`, so by the time this service runs the module is already in the kernel and the insmod is skipped. The unit ships inside the sysext, so it only exists once PREINIT has merged the sysext: it retries the insmod after PREINIT, but it is no backup for a missing or broken PREINIT registration (e.g., midclt failed during install). A real insmod failure (version mismatch, missing device) is still surfaced rather than swallowed by `ExecStart=-`.

## TrueNAS Sysext Activation

TrueNAS does **not** use the standard `systemd-sysext merge` path (`/var/lib/extensions/`). Instead, activation uses a symlink in `/run/extensions/` that points at the image on the data pool:

```
/mnt/<pool>/.config/hailo/hailo.raw  ← the actual file (data pool, persistent)
           ↓ symlink
/run/extensions/hailo.raw            ← where systemd-sysext looks (tmpfs)
           ↓ systemd-sysext refresh
/usr/ overlayfs merge                ← files appear in /usr/
```

`systemd-sysext` loop-mounts whatever the symlink resolves to. `loop_device_make_by_path()` is filesystem-agnostic, so the image can live on the ZFS data pool just as well as on the boot pool, and there is no need to copy it under `/usr/` first. Keeping the only copy on the data pool also means it already survives a TrueNAS update (which reclones `/usr` from scratch).

The activation sequence (`install.sh`):

1. Image already on the data pool at `/mnt/<pool>/.config/hailo/hailo.raw`
2. `rm -f /run/extensions/hailo.raw` and `systemd-sysext unmerge` - drops a previous merge ("No extensions found" is fine; any other unmerge failure stops the install)
3. Create symlink: `ln -sf /mnt/<pool>/.config/hailo/hailo.raw /run/extensions/hailo.raw`
4. `systemd-sysext refresh` - merges the sysext via overlayfs
5. `ldconfig` - updates shared library cache

At boot, PREINIT runs steps 3 to 5 only.

The deactivation sequence (`restore.sh`):

1. `rmmod hailo_pci` - refused while the module is in use unless `--force` is given, which leaves it loaded until a reboot
2. `rm -f /run/extensions/hailo.raw`
3. `systemd-sysext unmerge` - drops the overlay of every sysext
4. `systemd-sysext refresh` and `ldconfig` - re-merges any other sysext still linked in `/run/extensions/` (e.g. NVIDIA)

Because nothing is written under `/usr/`, neither activation nor deactivation toggles the `/usr` ZFS `readonly` property.

**Note:** Raw `systemd-sysext merge` does not work on TrueNAS because `/var/lib/extensions/` does not exist.

## Firmware Handling

### Why Firmware Is Not in the Release

Hailo-8 firmware (`hailo8_fw.bin`) is proprietary. Hailo's EULA prohibits redistribution. Including it in GitHub releases would violate the license.

### Install-Time Firmware Download

The install script downloads firmware directly from Hailo's S3 bucket:

```
https://hailo-hailort.s3.eu-west-2.amazonaws.com/Hailo8/{VERSION}/FW/hailo8_fw.{VERSION}.bin
```

The version is extracted from the release tag (e.g., `k6.12.120-hailo4.21.0-r50` → `4.21.0`).

### Firmware Injection into Sysext

Firmware cannot be placed at `/lib/firmware/hailo/` directly because `/lib` is on a separate read-only ZFS dataset from `/usr`. Instead, firmware is injected into the sysext squashfs:

```bash
unsquashfs -d /tmp/hailo-sysext-unpack /tmp/hailo.raw
mkdir -p /tmp/hailo-sysext-unpack/usr/lib/firmware/hailo
cp /tmp/hailo8_fw.bin /tmp/hailo-sysext-unpack/usr/lib/firmware/hailo/hailo8_fw.bin
mksquashfs /tmp/hailo-sysext-unpack /tmp/hailo.raw -noappend -comp zstd
```

When the sysext is merged, firmware appears at `/usr/lib/firmware/hailo/hailo8_fw.bin` → `/lib/firmware/hailo/hailo8_fw.bin` (via symlink), where the kernel firmware loader finds it.

### Firmware at Boot Time

The PREINIT script does **not** download firmware from the network. The `hailo.raw` on the pool already contains firmware (it was injected at install time), and PREINIT activates that image in place. This means:

- No network dependency at boot
- No risk of boot failure if Hailo's servers are down
- The firmware version is locked to what was installed

## Persistence Mechanism

TrueNAS updates replace the rootfs, wiping anything placed in `/usr/`. The persistence mechanism has two layers:

### Layer 1: Persistent Storage

The sysext image and its config live on a ZFS data pool (survives OS updates):

```text
/mnt/<pool>/.config/hailo/
├── hailo.raw                ← The sysext image itself (includes firmware), activated in place
├── .hailo-driver-version    ← HailoRT version (informational)
├── .hailo-repo              ← Source GitHub repo (used by preinit for error messages)
└── hailo-preinit.sh         ← The PREINIT script itself
```

### Layer 2: PREINIT Script

A script registered with TrueNAS via `midclt call initshutdownscript.create` with `"when": "PREINIT"`. Runs on every boot **before the middleware starts**, which means the Hailo device is ready before app containers (e.g., Frigate) launch.

Why PREINIT and not POSTINIT:

- PREINIT runs after ZFS pools are mounted but before the middleware starts apps
- POSTINIT runs after the middleware is up, by which time app containers may already be starting
- The script only uses `systemd-sysext`, `ln`, and `insmod` - all available at PREINIT time
- The timeout is set to 30 seconds (default is 10, which is too tight for the sysext refresh)

The script:

1. Finds the image at `/mnt/<pool>/.config/hailo/hailo.raw` (scans `/mnt/*/.config/hailo/`)
2. Symlinks `/run/extensions/hailo.raw` at it and runs `systemd-sysext refresh` (the `/run/extensions/` symlink is on tmpfs and gone after every reboot)
3. Loads kernel module via `insmod`

There is no copy step or ZFS `readonly` toggle: the image is activated in place on the data pool, so the same path works on a normal reboot and after a TrueNAS update. The script is idempotent - re-running it just re-points the symlink and refreshes.

### Pool Selection

The install script selects a persistent storage pool in this order:

1. `--persist-path=PATH` - exact path (highest priority)
2. `--pool=NAME` - specific pool name → `/mnt/<NAME>/.config/hailo`
3. **Existing config** - the one `/mnt/*/.config/hailo` directory left by an earlier install
4. **Only data pool** - when the box has exactly one ZFS pool besides `boot-pool` → `/mnt/<pool>/.config/hailo`
5. **Prompt** - otherwise (several pools, or several existing config dirs) the installer asks on the terminal; with no controlling terminal it exits and asks for `--pool` or `--persist-path`

## Read-Only Filesystem Constraints

TrueNAS has multiple read-only ZFS datasets:

| Path | Writable? | Notes |
| --- | --- | --- |
| `/usr` | No (ZFS readonly) | Can be temporarily unlocked via `zfs set readonly=off` |
| `/lib` | No (separate ZFS dataset) | Symlink to `/usr/lib` but on its own readonly dataset |
| `/lib/modules` | No | Part of the `/lib` dataset |
| `/lib/firmware` | No | Part of the `/lib` dataset |
| `/run/extensions` | Yes (tmpfs) | Where sysext symlinks go |
| `/mnt/<pool>` | Yes | ZFS data pools, persistent |

This is why:

- Firmware goes inside the sysext (merged into `/usr/lib/firmware/` via overlayfs)
- `insmod` is used instead of `modprobe` (can't run `depmod` on read-only `/lib/modules`)
- `hailo.raw` is kept on the writable data pool and activated in place, so `/usr` never has to be unlocked

## Automated Version Monitoring

A single daily workflow (`check-releases.yml`, 06:00 UTC) monitors the upstreams and updates `.github/tracked-versions.json`:

### TrueNAS stable trains

`tracked-versions.json` lists every supported train in `truenas_trains`. `.github/scripts/plan-stable-builds.py` reads `download.truenas.com` directly, in both of its layouts: `TrueNAS-SCALE-<codename>/<version>/` up to 25.10, `TrueNAS-<major>/<version>/` from 27 on (TrueNAS dropped codenames with 27). For every supported train it:

- Lists the downloadable versions and resolves each one's kernel (`.github/kernel-map.json`, else the version's `rootfs.mtree`)
- Plans a build of the newest version shipping each kernel that has no build of the current driver for that train, at most 4 per run. Only a version whose ISO and `.sha256` are published is built; while the newest is still uploading, an older version shipping the same kernel stands in
- Moves the train's tracked `version` to its newest version whose ISO and `.sha256` are published

A new major on `download.truenas.com` becomes a new train automatically, and the previous newest train is supported for two more years (`supported_until`). A new TrueNAS release often ships a different kernel, requiring a recompiled `hailo_pci.ko`; point releases that reuse a kernel need no build.

### HailoRT half

Enumerates tags reachable from `hailort-drivers`'s `hailo8` branch (not `master`, which tracks Hailo-10/15), capped at the HailoRT version Frigate pins on `dev`: `HAILORT_VERSION` in `frigate/detectors/plugins/hailo.py`, cross-checked against `hailo_version` in `docker/hailo8l/user_installation.sh` (a disagreement refuses the bump). The cap is the gate: HailoRT enforces exact-match between kernel driver and userspace library, and Frigate is the consumer the sysext exists to serve. Updates `hailo.driver` in `tracked-versions.json`.

### Consolidated commit and dispatch

If anything moved, the workflow writes the state file in one commit and dispatches the builds. Every dispatch names the TrueNAS version and driver, and the daily check also passes the train's runner and ISO URL from its plan; a manual run that leaves them blank gets them from the version's train in `tracked-versions.json`, so no defaults-sync step is needed. Every build publishes as a pre-release with a hardware-test issue, and no installer serves it until a human verifies it on Hailo-8 hardware and closes that issue as completed: `promote.yml` then writes `<!-- verified-train: KEY -->` into the release notes for the build's TrueNAS train, and makes the build a full release, stable or preview. There is no option to publish straight to Latest: a full release without that marker would count as approved for every train.
