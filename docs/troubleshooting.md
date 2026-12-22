# Troubleshooting

## Kernel version mismatch after a TrueNAS update

After TrueNAS updates the underlying kernel, the boot-time PREINIT script
logs the following and `/dev/hailo0` will not initialize:

```
[hailo-preinit] ERROR: Kernel version mismatch - running <new-kver> but sysext has module for <old-kver>
[hailo-preinit] ERROR: TrueNAS was likely updated. Download a new hailo.raw release matching <new-kver>
[hailo-preinit] ERROR: Visit https://github.com/<repo>/releases
```

This is **expected** behavior on a TrueNAS upgrade - not a bug. The Hailo
kernel module is compiled against an exact kernel version, so the previous
sysext is no longer compatible.

### Recovery

1. Check the running kernel:

   ```bash
   uname -r
   ```

2. Visit the releases page printed in the error message.

3. Find the release whose tag matches your running kernel
   (`k<kernel>-hailo<driver>-r<run>`, e.g. `k6.12.120-...` for kernel
   `6.12.120-production+truenas`). Older releases use `v<truenas>-...` tags;
   either way the release notes record the exact kernel the build targets.

4. If a matching release exists, re-run the installer:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/truenas-community-sysexts/hailo8-support/main/get.sh \
     | sudo bash
   ```

   The installer downloads the matching `hailo.raw` and replaces the
   stale sysext on the persistent pool. The next boot succeeds. It only
   installs a build a hardware test approved for your TrueNAS train: if the
   matching release is still a pre-release waiting for that test, the
   installer stops and links the issue instead. See
   [No approved build for your kernel yet](#no-approved-build-for-your-kernel-yet).

5. If no matching release exists yet, the daily auto-build workflow
   picks up new TrueNAS versions within ~24 hours of the ISO being
   published at `download.truenas.com`. Wait for the build to land and
   pass its hardware test, then repeat step 4. If a build is overdue, open an issue.

### Why this can't be fixed automatically

The PREINIT script can detect the mismatch but cannot fix it on its own:
downloading a new `hailo.raw` requires network access, and PREINIT runs
before the network stack is reliably up. Recovery is intentionally a
human step.

## No approved build for your kernel yet

The installer only installs a build that a hardware test approved for your
TrueNAS train (see [Per-train approval](install.md#per-train-approval)). A
new build is a pre-release with an open hardware-test issue until someone
verifies it on real hardware, so for a while the installer stops with:

```
No stable release found for kernel <kver> (TrueNAS <version>).
Only a build a hardware test approved for TrueNAS train <train> is installed;
nothing unapproved is, on stable or preview systems.
A build for this kernel is awaiting hardware-test sign-off for train <train>.
It installs once its test issue is closed as completed:
  <tag>: https://github.com/<repo>/issues?q=...
```

The link opens that build's hardware-test issue. It is the one step left:
once a tester closes it as completed, the same one-liner installs the
build. If you have the hardware, the issue body lists the exact test steps;
testing it yourself and reporting back is the fastest way to get it
approved. Installing it before then is possible by hand (the issue's
steps), but it is untested on your train.

## Reinstalling while `hailo_pci` is loaded

Re-running `install.sh` on the same kernel (for example a newer build for
the kernel you are already running) finds the module loaded and prints:

```
hailo_pci already loaded, skipping insmod: this build's module loads at the next reboot
```

The installer never unloads a live module, so the loaded one stays in use
until you reboot. If the new build changes the HailoRT version, the old
module and firmware also stay active until then, so `hailortcli` can fail
with a driver version mismatch or show the old firmware version. Reboot to
switch over.

## Unused boot-pool copy after upgrading from an older release

Releases before in-place activation copied the image to the boot pool at
`/usr/share/truenas/sysext-extensions/hailo.raw` and linked
`/run/extensions/hailo.raw` to it. Current releases activate the image on
the data pool instead, so after an upgrade the old copy (a few MB) is left
behind. `install.sh --check` reports it:

```
i Unused boot-pool copy /usr/share/truenas/sysext-extensions/hailo.raw left by an older install (informational)
```

An uninstall (`restore.sh`, `uninstall.sh` or `get.sh --uninstall`) ends
with a note about it instead:

```
Note: /usr/share/truenas/sysext-extensions/hailo.raw is a copy an older install left on the boot pool.
  Nothing reads it, and the next TrueNAS update removes it. To remove it
  sooner, see "Unused boot-pool copy" in docs/troubleshooting.md.
```

It is not a warning or a failure. Nothing reads the file once
`/run/extensions/hailo.raw` points at the data pool, and the next TrueNAS
update removes it (the update installs a fresh boot environment). The
installer leaves it alone on purpose: deleting it means making `/usr`
writable, which in-place activation exists to avoid.

### Optional manual removal

Only if you want the space back before the next update. Run these blocks in
bash (start one with `bash` if your login shell is zsh), so the `#` notes
are read as comments. First confirm the copy is unused:

```bash
readlink /run/extensions/hailo.raw   # must print /mnt/<pool>/.config/hailo/hailo.raw
```

After an uninstall that link is gone, and the copy is unused anyway: skip
this check.

The removal briefly unmerges every sysext (Hailo, and NVIDIA if installed),
the same as a reinstall does, so stop apps that use them first (for example
Frigate). Then:

```bash
sudo systemd-sysext unmerge                   # /usr is the plain ZFS dataset again
USR_DATASET=$(sudo zfs list -H -o name /usr)
echo "$USR_DATASET"                           # expect boot-pool/ROOT/<version>/usr
sudo zfs set readonly=off "$USR_DATASET"
sudo rm -f /usr/share/truenas/sysext-extensions/hailo.raw
sudo zfs set readonly=on "$USR_DATASET"
sudo systemd-sysext refresh                   # re-merge every sysext in /run/extensions
sudo ldconfig
```

The unmerge comes first because a sysext overlay mounted on `/usr` blocks
the `readonly=off` remount (older installers unmerged first for the same
reason). If the dataset is not the expected one, or a step fails, stop
there: run `sudo zfs set readonly=on "$USR_DATASET"` (if it was set off) and
`sudo systemd-sysext refresh`, then start your apps again. The leftover file
itself is harmless.

## `sudo: argv[2] mismatch` and the installer is killed

On TrueNAS 24.10 through 25.10, a run through `sudo` (including a root
shell opened with `sudo su` or `sudo -i`) can end like this:

```
sudo: argv[2] mismatch, expected "...", got "..."
```

TrueNAS turns on sudo's `log_subcmds` on these versions, and the sudo it
ships kills any command with a single argument of 4096 bytes or more. The
installers in releases built before the fix passed their release picker to
Python as one 9.3 KB argument.

`get.sh` on `main` is fixed. It picks the release itself and hands that
release's scripts what they would otherwise look up: the downloaded image,
firmware version and firmware sha for an install, and `restore.sh` beside
`uninstall.sh`. The release's own picker never runs, so the README one-liner
works with every release:

```bash
curl -fsSL https://raw.githubusercontent.com/truenas-community-sysexts/hailo8-support/main/get.sh | sudo bash
```

An older release's `install.sh` without a local image, or its `uninstall.sh`
piped from curl, still fails under sudo. Use `get.sh` (add `--release=<tag>`
to pick a release), or run it from a real root login (SSH or console as
root).

## An app is down after a reboot: `no such file or directory`

`sudo docker inspect <container> --format '{{.State.Error}}'` names a file under `/usr`, often
one of NVIDIA's. The container started while a boot script was merging a sysext, which takes the
files of all merged sysexts away for a moment. Start it again from the Apps UI or with
`sudo docker start <container>`.

Current releases make Docker wait for the boot scripts, for at most 60 seconds. Every installed
sysext from this org does this for all of them, so one up-to-date sysext is enough, as long as
its boot script runs before Docker starts. To see whether Docker waited on this boot:

```bash
systemctl show docker.service -p ExecStartPre   # names ix-preinit.service
```
