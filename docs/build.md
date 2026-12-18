# How It Works

## Build Process

This project compiles the Hailo driver standalone (~15-30 minutes):

1. Downloads the TrueNAS ISO for the target version
2. Extracts kernel headers from the nested rootfs squashfs
3. Detects the real kernel version (e.g., `6.12.33-production+truenas`)
4. Compiles `hailo_pci.ko` against those exact headers, with the GCC version the kernel was built with (read from the headers)
5. Builds HailoRT userspace (libhailort, hailortcli) from source
6. Packages everything as a squashfs sysext image (without firmware)

The runner image is pinned per train in `.github/tracked-versions.json` (`ubuntu-22.04` for 25.10 on Debian Bookworm, `ubuntu-24.04` for 27 on Trixie), so binaries link against a GLIBC that's no newer than the TrueNAS rootfs's. See [Build runner resolution](architecture.md#build-runner-resolution) for how the pins are set.

## Firmware Handling

Hailo-8 firmware is proprietary and this project does not redistribute it. Instead:

- At **install time**: firmware is downloaded from Hailo's S3 servers and injected into the sysext squashfs
- At **boot time**: the sysext on the data pool already contains firmware - no network access needed
- The firmware version is determined from the release tag (e.g., `k6.12.120-hailo4.21.0-r50` → version `4.21.0`)

## TrueNAS-Specific Details

- **Sysext activation** uses TrueNAS's middleware pattern (symlink in `/run/extensions/` + `systemd-sysext refresh`), not the standard `systemd-sysext merge`
- **Module loading** uses `insmod` instead of `modprobe` because `/lib/modules` is on a read-only ZFS dataset where `depmod` cannot write
- **Firmware** is injected into the sysext squashfs because `/lib/firmware` is also read-only

## Automated Updates

A single daily GitHub Actions workflow (`check-releases.yml`, 06:00 UTC) monitors the upstreams and keeps `.github/tracked-versions.json` current:

- **Stable trains**: `tracked-versions.json` lists every supported TrueNAS train (`truenas_trains`), each with its download directory, its pinned build runner and, for an older train, the last day it gets builds (`supported_until`). A train keeps getting builds for two years after the next major ships (25.10 until 2028-12-08); the file holds the current trains and dates. `.github/scripts/plan-stable-builds.py` lists each supported train's downloadable versions on `download.truenas.com`, resolves every version's kernel (from `.github/kernel-map.json`, or the version's `rootfs.mtree`), and plans a build of the newest version shipping any kernel that has no build of the current driver for that train yet. A build waiting for its hardware test, a kept draft, or a build already queued or running counts as built, so nothing is built twice; deleting a release is how to force a rebuild. At most 4 builds are dispatched per run, newest train and newest version first; the rest follow on the next run. The plan is recomputed from scratch every run, so a lost dispatch is simply planned again. A version whose build failed in the last 7 days is skipped with a warning instead of retried daily; fix the cause and run `build.yml` by hand. A version whose kernel cannot be read (no `rootfs.mtree`) is built once, with a warning, in case it ships a new kernel.
- **New majors**: TrueNAS ships one major a year (27, 28, ...) under `download.truenas.com/TrueNAS-<major>/` and no longer uses codenames. When the first final ISO of a new major appears, the daily check adds it to `truenas_trains` with the preview's runner, and gives the previous newest train two more years of builds unless it already has a `supported_until`. That needs `truenas_preview` to still be on the same major. If the preview has already moved on to the next major, the check adopts nothing and reports an error, and the train has to be added by hand with its runner.
- **TrueNAS preview**: tracks the latest TrueNAS beta or RC (`truenas_preview.version`, e.g. `27.0.0-RC.1`; TrueNAS 26 was renamed 27 at its first RC). Previews are published on `iso.sys.truenas.net` in one directory per channel, and the directory moves with the release (`TrueNAS-26-BETA/`, then `TrueNAS-27-RC/`). So this half runs `.github/scripts/latest-preview.py` over the server's root index (every channel) plus the tracked `truenas_preview.channel_url` listing, picks the highest `X.Y.Z-BETA.N` / `-RC.N`, gates on the ISO being uploaded, and moves `truenas_preview.version` and `channel_url` together. The runner is pinned (`truenas_preview.runner`); set it by hand when a new major's first beta needs a newer runner.
- **HailoRT**: looks for new tags reachable from `hailort-drivers`'s `hailo8` branch, capped at the HailoRT version Frigate pins on `dev` (`HAILORT_VERSION` in `frigate/detectors/plugins/hailo.py`, which must agree with `hailo_version` in `docker/hailo8l/user_installation.sh`). When the cap allows, it stages a bump of `hailo.driver`.

If anything moved, the workflow writes the file in one commit and dispatches builds. A **HailoRT bump rebuilds every supported kernel** (Frigate needs the kernel driver to match its HailoRT exactly), paced by the 4-builds-a-run cap, and builds the preview target too while the preview's major is still in beta or RC (once that major is a tracked stable train, its leftover RC is not rebuilt). Until a rebuilt kernel passes its hardware test, the installer keeps serving that kernel's previous approved build. Run the workflow by hand with **dry_run** checked to see the plan and the `tracked-versions.json` change without committing or dispatching anything. Every build publishes as a pre-release with a hardware-test issue, and nothing installs it until that test signs it off (see [Per-train sign-off](#per-train-sign-off)). A signed-off build, stable or preview (`preview-hardware-test` label), becomes a full release approved for its own train only (27 for a 27 RC build), and a stable system still never installs a preview build.

## Per-train sign-off

A hardware test on a TrueNAS train approves a build for that train's systems only. The **train** is the major version from 26 on (every 27.x release, RCs included, is train `27`) and major.minor before that (`25.10`).

- `build.yml` publishes every build as a **pre-release** and opens its hardware-test issue: `hardware-test` for a stable build, `preview-hardware-test` for a preview one. There is no option to publish straight to Latest: a full release without a `verified-train` marker counts as approved for every train (the grandfather rule below), so it would reach every system untested.
- Closing the issue as **completed** runs `promote.yml`. It reads the build's train from the release notes header (`for TrueNAS SCALE <version>`) and appends `<!-- verified-train: <train> -->` to the release notes, once. The build, stable or preview, is promoted in the same update: flipped to a full release (a build that passed a hardware test is a release, whichever train it was tested on), the changelog appended from the previous full release of the same channel, and marked Latest when it is the newest signed-off build on any train by build order (the `-r<N>` run number), so signing off an older build late never moves Latest backwards. A stable system still never installs a preview build. Closing as **not planned** changes nothing.
- `get.sh` and `install.sh` install a build on a train only when its notes carry that train's marker, or when it is a full release with no marker at all (promoted before per-train sign-off, 2026-09-19, and grandfathered). There is no fallback to an unverified build, on stable or preview systems. The grandfather rule never covers a preview build: a preview release with no marker is approved for no train. Preview builds signed off before that date got a one-time `verified-train: 26` marker by hand, and every signed-off preview build was made a full release on 2026-10-06.
- The kernel stays the primary key: an approved build installs only on the exact kernel it targets, from its own train. GitHub's "Latest" flag no longer selects anything for `get.sh`; the older `releases/latest/download/install.sh` one-liner still runs the Latest release's installer, which applies the same rule once it is a release from this change on.

## Kernel-keyed builds

A sysext's kernel modules bind to the exact kernel string (vermagic must
equal `uname -r`), and TrueNAS point releases usually reuse the previous
release's kernel. The pipeline is keyed accordingly:

- check-releases.yml builds per kernel, not per version: a TrueNAS version
  whose kernel already has a build of the current driver for its train
  needs nothing, and the installer serves it by kernel match. Preview
  (BETA/RC) builds never count, since a stable system never installs one.
- A new kernel or a driver bump always builds.
- install.sh (and get.sh, which carries the same selection code) selects
  releases approved for the box's train (see above) by matching `uname -r`
  against the release's `Target kernel` row, falling back to the short
  kernel encoded in a k-tag when a body lost its row (the same rule
  check-releases' build planner uses), then verifies the downloaded image's
  own `usr/lib/modules/<kernel>` directory before installing. Kernel
  matching is additionally scoped to the box's TrueNAS train, because the
  sysext also ships userspace (libhailort, hailortcli) built against that
  train's base system. The `hailo.kver`
  asset carries the same kernel string in machine-readable form for
  external tooling; install.sh does not read it (the notes row is the one
  key every release has, since older immutable releases predate the asset).
- New releases are tagged `k<kernel>-hailo<driver>-r<run>` (short kernel,
  e.g. `k6.12.91`). Releases published before the migration keep their
  `v<version>` tags; both install the same way.
- Hardware-test sign-off is per build, which now means per kernel and
  train: one verification covers every TrueNAS version of that train
  sharing that kernel.

## Custom Builds

If you need a build for a TrueNAS version or HailoRT version that doesn't have a pre-built release, you can build your own using GitHub Actions - no local build environment needed.

### Fork and Build

1. **Fork** this repository on GitHub
2. Go to **Actions** > **Build Hailo Sysext** > **Run workflow**
3. Fill in the parameters:
   - **TrueNAS version** (required) - e.g., `27.0.1` or `25.10.2.1`. The ISO URL and runner come from the version's train in [`.github/tracked-versions.json`](../.github/tracked-versions.json). For a version no tracked train holds (a beta on `iso.sys.truenas.net`, say), also fill in **ISO URL** and **Runner**.
   - **HailoRT driver version** (required) - e.g., `4.21.0` (must match a tag in [hailo-ai/hailort-drivers](https://github.com/hailo-ai/hailort-drivers))
   - **Train name** - leave blank. It only labels the release notes header (`Goldeye`, `27`).
4. The workflow builds `hailo.raw` and creates a GitHub release in your fork (~15-30 min, ~5 min cached)
5. Install it with `get.sh`, passing `--repo=<you>/<fork> --release=<tag>` after `bash -s --` (pin the tag: the new build is a pre-release that no train has signed off yet), or download `hailo.raw` and install manually

### When to Build Custom

- **New TrueNAS release** not yet covered by a pre-built release (the daily check workflow usually catches these within 24 hours of the ISO going live)
- **Different HailoRT version** - you want to test a newer or older driver version
- **Modified build** - you've forked the repo to change build options, add patches, etc.

### Version Defaults

The TrueNAS version and HailoRT driver version are required: the run title (`Build <version> driver <driver>`) and the concurrency group name the target, so the daily check sees a manual build as in flight and two runs of the same target queue instead of running side by side. The other inputs default to blank, and the build's `resolve` job fills them in at runtime from the version's train in `.github/tracked-versions.json`: its runner, ISO URL and train name.
