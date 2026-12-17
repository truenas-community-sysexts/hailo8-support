#!/usr/bin/env python3
"""Helpers for the stable TrueNAS trains in .github/tracked-versions.json.

Every supported train is one entry in "truenas_trains":

    {"codename": "Goldeye", "version": "25.10.9",
     "dir_url": "https://download.truenas.com/TrueNAS-SCALE-Goldeye/",
     "runner": "ubuntu-22.04", "supported_until": "2028-12-08"}

A train is identified by its train key, derived from a version the same way
install.sh's truenas_train_key does: the major version from 26 on (27.0.1 is
train 27, RCs included), major.minor before that (25.10). Keep the two in
sync. codename only exists for trains from before 27, whose download
directory is named after it; TrueNAS 27 dropped codenames. version is the
newest version the daily check has seen. supported_until is the last day the
train gets builds.

The script is the same in every kernel-keyed sysext repo.

CLI, for workflow steps:
    truenas_trains.py resolve <version> [tracked-versions.json]
        iso_url=, runner= and train_name= lines for $GITHUB_OUTPUT. Fails
        with ::error when no tracked train holds the version, or when the
        version is a BETA/RC (those come from iso.sys.truenas.net: pass
        iso_url and runner explicitly).
    truenas_trains.py train-name <version> [tracked-versions.json]
        The train's display name: its codename, else its train key.
    truenas_trains.py newest [tracked-versions.json]
        The newest tracked train's version.
"""
import datetime
import json
import re
import sys

DEFAULT_PATH = ".github/tracked-versions.json"
DOWNLOAD_ROOT = "https://download.truenas.com/"
PREVIEW_RE = re.compile(r"-(?:BETA|RC)", re.IGNORECASE)


def train_key(version):
    """'27.0.1' -> '27', '27.0.0-RC.1' -> '27', '25.10.3.1' -> '25.10',
    '' when the version has none."""
    major, dot, rest = version.partition(".")
    if not major.isdigit():
        return ""
    if int(major) >= 26:
        return major
    minor = re.match(r"[0-9]*", rest).group(0)
    return major + "." + minor if dot and minor else ""


def key_order(key):
    """Sortable form of a train key: '25.10' -> (25, 10), '27' -> (27,)."""
    return tuple(int(p) for p in key.split("."))


def is_preview(version):
    return bool(PREVIEW_RE.search(version))


def trains(tracked):
    return tracked.get("truenas_trains") or []


def entry_key(entry):
    return train_key(entry.get("version", ""))


def display_name(entry):
    return entry.get("codename") or entry_key(entry)


def is_scale_dir(dir_url):
    return "/TrueNAS-SCALE-" in dir_url


def iso_url(entry, version):
    """TrueNAS-SCALE-<v>.iso under a codename dir, TrueNAS-<v>.iso from 27 on."""
    prefix = "TrueNAS-SCALE-" if is_scale_dir(entry["dir_url"]) else "TrueNAS-"
    return f"{entry['dir_url']}{version}/{prefix}{version}.iso"


def mtree_url(entry, version):
    return f"{entry['dir_url']}{version}/rootfs.mtree"


def entry_for_version(tracked, version):
    key = train_key(version)
    for entry in trains(tracked):
        if key and entry_key(entry) == key:
            return entry
    return None


def newest_entry(tracked):
    entries = trains(tracked)
    return max(entries, key=lambda e: key_order(entry_key(e))) if entries else None


def supported(entry, today):
    until = entry.get("supported_until")
    return not until or today <= datetime.date.fromisoformat(until)


def load(path=DEFAULT_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump(data, path=DEFAULT_PATH):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def _fail(msg):
    print(f"::error title=truenas_trains::{msg}", file=sys.stderr)
    sys.exit(1)


def main(argv):
    if len(argv) < 2 or argv[1] not in ("resolve", "train-name", "newest"):
        print(__doc__, file=sys.stderr)
        return 2
    cmd = argv[1]
    if cmd == "newest":
        tracked = load(argv[2] if len(argv) > 2 else DEFAULT_PATH)
        entry = newest_entry(tracked)
        if entry is None:
            _fail("tracked-versions.json lists no truenas_trains")
        print(entry["version"])
        return 0
    if len(argv) < 3 or not argv[2]:
        _fail(f"{cmd} needs a TrueNAS version")
    version = argv[2]
    tracked = load(argv[3] if len(argv) > 3 else DEFAULT_PATH)
    entry = entry_for_version(tracked, version)
    if cmd == "train-name":
        print(display_name(entry) if entry else train_key(version))
        return 0
    if is_preview(version):
        _fail(f"{version} is a preview (BETA/RC) version; its ISO is not on "
              "download.truenas.com. Pass iso_url and runner explicitly.")
    if entry is None:
        _fail(f"no tracked TrueNAS train holds {version} (train "
              f"{train_key(version) or 'unknown'}). Add the train to "
              ".github/tracked-versions.json, or pass iso_url and runner "
              "explicitly.")
    print(f"iso_url={iso_url(entry, version)}")
    print(f"runner={entry['runner']}")
    print(f"train_name={display_name(entry)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
