#!/usr/bin/env python3
"""Plan the stable builds check-releases.yml dispatches.

Every supported TrueNAS train in .github/tracked-versions.json should have a
build of the current driver for every kernel its downloadable versions ship.
This script works that out from the current state each run, instead of
reacting to a "new version" event, so a lost dispatch or a deleted release is
simply planned again by the next run.

Each run:

  1. Adopts a new major. TrueNAS publishes each major under
     download.truenas.com/TrueNAS-<N>/ (from 27 on, one major a year). The
     first final ISO of a major above every tracked train adds the train,
     with the preview block's runner (the preview built that major already),
     and gives the previous newest train two more years of builds
     (supported_until) unless it already has a date. When the preview block
     is on another major, nothing is adopted and the run reports an error:
     the runner has to be set by hand.
  2. Lists the downloadable versions of every supported train from its
     directory listing (a train past supported_until gets no builds) and
     resolves each one's kernel, from .github/kernel-map.json or else the
     version's rootfs.mtree.
  3. Counts a kernel as covered when a release, draft and pending ones
     included, is a non-preview build of this driver for the same train
     (train key from its notes header) that targets the kernel (Target kernel
     row, or an approved k-tag of the kernel when the row is gone). A build
     of the same train already queued or running (build.yml's run title)
     also covers its version's kernel. Deleting a release is how to force a
     rebuild. A version whose kernel cannot be read is built once, with a
     warning, unless a release of that exact version exists.
  4. Plans a build of the newest version shipping each uncovered kernel
     whose ISO and .sha256 are published (an older version of the same
     kernel stands in while the newest is still uploading), newest train
     and newest version first, at most --max-builds per run. The rest wait
     for the next run. A version whose build failed recently (--failed) is
     skipped with a warning, so a broken build does not take a slot every
     day.
  5. Moves each train's tracked version to its newest version whose ISO and
     .sha256 are published.

Matching rules mirror install.sh's release selection; tests hold both to the
shared release fixtures. The script is the same in every kernel-keyed sysext
repo: --tag-prefix is the driver token in release tags (hailo, gasket,
memryx).

Usage (see .github/workflows/check-releases.yml):
    gh api --paginate "repos/${REPO}/releases?per_page=100" \\
        | plan-stable-builds.py --tracked .github/tracked-versions.json \\
              --kernel-map .github/kernel-map.json \\
              --tag-prefix hailo --driver 4.21.0 \\
              --inflight inflight.txt --failed failed.txt

Writes builds=<JSON list>, trains_changed=true|false and summary=<text> to
stdout for $GITHUB_OUTPUT, decisions to stderr. tracked-versions.json is
rewritten only when a train moved. Exits non-zero only on a malformed
tracked-versions.json or an unreadable releases payload; a listing or fetch
failure only means fewer builds this run.
"""
import argparse
import datetime
import json
import re
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import truenas_trains as tt  # noqa: E402

ROOT = tt.DOWNLOAD_ROOT
# Root index entry of a final release ISO: TrueNAS-27/27.0.1/TrueNAS-27.0.1.iso.
# BETA/RC, Nightlies and codename dirs never match.
ROOT_ISO_RE = re.compile(
    r'href="\.?/?TrueNAS-(\d+)/(\d+(?:\.\d+){1,4})/TrueNAS-\2\.iso["?]')
VERSION_DIR_RE = re.compile(r'href="\.?/?(\d+(?:\.\d+){1,4})/')
KVER_RE = re.compile(r"usr/lib/modules/([0-9][^/\s]*production[^/\s]*)")
KER_RE = re.compile(r"Target kernel\s*\|\s*`([^`]+)`")
HDR_RE = re.compile(r"for TrueNAS SCALE (\S+)")
PRE_RE = re.compile(r"-(BETA|RC)", re.IGNORECASE)
VT_RE = re.compile(r"^[ \t]*<!--\s*verified-train:\s*([^\s>]+?)\s*-->", re.M)
# build.yml's run-name.
TITLE_RE = re.compile(r"^Build (\S+) driver (\S+)$")


def log(msg):
    print(msg, file=sys.stderr)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "sysext-check"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


def exists(url):
    req = urllib.request.Request(url, method="HEAD",
                                 headers={"User-Agent": "sysext-check"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status == 200
    except Exception:
        return False


def version_order(version):
    return tuple(int(p) for p in version.split("."))


def read_releases(text):
    """gh api --paginate output: one JSON array per page, concatenated."""
    decoder = json.JSONDecoder()
    data, pos = [], 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        doc, pos = decoder.raw_decode(text, pos)
        if isinstance(doc, dict):
            raise ValueError(f"GitHub API returned: {doc.get('message', doc)!r}")
        data.extend(doc)
    return data


def root_versions(root_html):
    """{major: [final versions with a listed ISO]} from the root index."""
    found = {}
    for major, version in ROOT_ISO_RE.findall(root_html):
        if tt.train_key(version) == major:
            found.setdefault(major, set()).add(version)
    return {k: sorted(v, key=version_order) for k, v in found.items()}


def two_years_after(day):
    try:
        return day.replace(year=day.year + 2)
    except ValueError:  # 29 February
        return day.replace(year=day.year + 2, day=28)


def adopt_majors(tracked, by_major, today):
    """Append a train for each new major. Returns the adopted keys."""
    trains = tracked["truenas_trains"]
    newest = max(tt.key_order(tt.entry_key(t)) for t in trains)
    adopted = []
    for major in sorted(by_major, key=int):
        if tt.key_order(major) <= newest:
            continue
        preview = tracked["truenas_preview"]
        if tt.train_key(preview["version"]) != major:
            print(f"::error title=TrueNAS train not adopted::TrueNAS {major} "
                  f"({by_major[major][-1]}) is out, but truenas_preview is on "
                  f"{preview['version']}, so no runner is known for {major}. "
                  "Add the train to tracked-versions.json by hand.",
                  file=sys.stderr)
            continue
        previous = tt.newest_entry(tracked)
        if not previous.get("supported_until"):
            previous["supported_until"] = two_years_after(today).isoformat()
        trains.insert(0, {"version": by_major[major][-1],
                          "dir_url": f"{ROOT}TrueNAS-{major}/",
                          "runner": preview["runner"]})
        newest = tt.key_order(major)
        adopted.append(major)
        print(f"::notice title=TrueNAS train adopted::TrueNAS {major} "
              f"({by_major[major][-1]}) is tracked from now on; train "
              f"{tt.display_name(previous)} gets builds until "
              f"{previous['supported_until']}", file=sys.stderr)
    return adopted


def train_versions(entry, fetch=fetch):
    """Downloadable final versions of a train, oldest first, or None when
    its listing cannot be read."""
    key = tt.entry_key(entry)
    try:
        html = fetch(entry["dir_url"])
    except Exception as e:
        print(f"::warning title=TrueNAS listing::cannot list "
              f"{entry['dir_url']} ({e}); no builds for train {key} this run",
              file=sys.stderr)
        return None
    versions = {v for v in VERSION_DIR_RE.findall(html) if tt.train_key(v) == key}
    return sorted(versions, key=version_order)


def kernel_of(entry, version, known, fetch=fetch):
    if version in known:
        return known[version]
    try:
        m = KVER_RE.search(fetch(tt.mtree_url(entry, version)))
    except Exception as e:
        log(f"  {version}: no rootfs.mtree ({e})")
        return None
    if not m:
        log(f"  {version}: rootfs.mtree names no kernel")
        return None
    return m.group(1)


def is_preview_release(tag, hdr):
    return bool(PRE_RE.search(tag) or (hdr and PRE_RE.search(hdr.group(1))))


def release_for_version(releases, version, tag_prefix, driver):
    """Tag of a stable release built from exactly this version with this
    driver, or None. Covers a version whose kernel is unknown."""
    token = f"{tag_prefix}{driver}-"
    for r in releases:
        tag = r.get("tag_name", "")
        hdr = HDR_RE.search(r.get("body") or "")
        if (hdr and hdr.group(1) == version and token in tag
                and not is_preview_release(tag, hdr)):
            return tag
    return None


def covering_release(releases, key, kver, tag_prefix, driver):
    """Tag of a release that covers kver on train key for this driver, or
    None."""
    token = f"{tag_prefix}{driver}-"
    short = kver.split("-")[0]
    for r in releases:
        tag = r.get("tag_name", "")
        body = r.get("body") or ""
        hdr = HDR_RE.search(body)
        if is_preview_release(tag, hdr):
            continue
        built = hdr.group(1) if hdr else ""
        if not built:
            # A headerless v-tag still names its version; a k-tag does not.
            tm = re.match(rf"v(.+?)-{re.escape(tag_prefix)}", tag)
            built = tm.group(1) if tm else ""
        if built and tt.train_key(built) != key:
            continue
        if token not in tag:
            continue
        m = KER_RE.search(body)
        if m:
            if m.group(1) == kver:
                return tag
            continue
        # The body lost its kernel row: only an approved k-tag of the kernel
        # can be told apart from a preview build.
        trains = set(VT_RE.findall(body))
        approved = key in trains if trains else not r.get("prerelease") and not r.get("draft")
        if approved and tag.startswith(f"k{short}-{tag_prefix}"):
            return tag
    return None


def titled_versions(titles, driver):
    """TrueNAS versions named by build.yml run titles for this driver."""
    out = set()
    for line in titles:
        m = TITLE_RE.match(line.strip())
        if m and m.group(2) == driver:
            out.add(m.group(1))
    return out


def plan(tracked, kernel_map, releases, tag_prefix, driver, root_html, today,
         max_builds, inflight=(), failed=(), fetch=fetch, exists=exists):
    """Returns (builds, moved) and updates tracked in place. inflight and
    failed are build.yml run titles: runs queued or running, and runs that
    failed recently."""
    known = {}
    for train_map in (kernel_map.get("trains") or {}).values():
        known.update(train_map)
    inflight = titled_versions(inflight, driver)
    failed = titled_versions(failed, driver)
    adopted = adopt_majors(tracked, root_versions(root_html), today)
    moved = [f"TrueNAS {k} (new train)" for k in adopted]

    iso_ready = {}

    def published(entry, version):
        if version not in iso_ready:
            url = tt.iso_url(entry, version)
            iso_ready[version] = exists(url) and exists(url + ".sha256")
        return iso_ready[version]

    candidates = []
    for entry in sorted(tracked["truenas_trains"],
                        key=lambda t: tt.key_order(tt.entry_key(t)),
                        reverse=True):
        key = tt.entry_key(entry)
        if not tt.supported(entry, today):
            log(f"Train {key}: end of support ({entry['supported_until']}); no builds")
            continue
        versions = train_versions(entry, fetch=fetch)
        if versions is None:
            continue
        for version in reversed(versions):
            if version_order(version) <= version_order(entry["version"]):
                break
            if published(entry, version):
                if key not in adopted:
                    moved.append(f"TrueNAS {version}")
                entry["version"] = version
                break
            log(f"  {version}: listed, ISO not published yet; tracked version stays")
        kernel_by_version, versions_by_kernel, unresolved = {}, {}, []
        for version in versions:
            kver = kernel_of(entry, version, known, fetch=fetch)
            if kver:
                kernel_by_version[version] = kver
                versions_by_kernel.setdefault(kver, []).append(version)
            else:
                unresolved.append(version)
        busy = {v for v in inflight if tt.train_key(v) == key}
        running = {kernel_by_version.get(v, known.get(v)) for v in busy}
        log(f"Train {key}: {len(versions)} downloadable versions, "
            f"{len(versions_by_kernel)} kernels")

        # Each target is (candidate versions, newest first; what it builds).
        targets = []
        for kver, shipping in versions_by_kernel.items():
            tag = covering_release(releases, key, kver, tag_prefix, driver)
            if tag:
                log(f"  {kver}: covered by {tag}")
                if any(r.get("tag_name") == tag and r.get("draft") for r in releases):
                    print(f"::warning title=Unpublished build::{tag} covers {kver} "
                          "but is still a draft (its publish failed); publish it, "
                          "or delete it to have it rebuilt", file=sys.stderr)
            elif kver in running:
                log(f"  {kver}: a build is already queued or running")
            else:
                targets.append((shipping[::-1], kver))
        # A version whose kernel cannot be read may ship a new kernel. Build
        # it once; its own release then covers it.
        for version in unresolved:
            tag = release_for_version(releases, version, tag_prefix, driver)
            if tag:
                log(f"  {version}: kernel unknown, built as {tag}")
            elif version in busy:
                log(f"  {version}: kernel unknown, a build is already queued or running")
            else:
                print(f"::warning title=Kernel unknown::{version} has no readable "
                      "rootfs.mtree; building it in case it ships a new kernel",
                      file=sys.stderr)
                targets.append(([version], "kernel unknown"))

        for shipping, what in sorted(targets, key=lambda t: version_order(t[0][0]),
                                     reverse=True):
            version = next((v for v in shipping if published(entry, v)), None)
            if version is None:
                log(f"  {what}: {shipping[0]}'s ISO is not published yet; next run")
                continue
            if version != shipping[0]:
                log(f"  {what}: {shipping[0]}'s ISO is not published yet; "
                    f"{version} ships the same kernel")
            if version in failed:
                print(f"::warning title=Build failing::the build of {version} "
                      f"with {tag_prefix} {driver} failed in the last few days; "
                      "not retried until that ages out. Fix it and run "
                      "build.yml by hand.", file=sys.stderr)
                continue
            log(f"  {what}: not built for {tag_prefix} {driver}; build {version}")
            candidates.append({"truenas_version": version,
                               "train_name": tt.display_name(entry),
                               "runner": entry["runner"],
                               "iso_url": tt.iso_url(entry, version)})
    builds = candidates[:max_builds]
    for c in candidates[max_builds:]:
        log(f"Deferred to the next run (at most {max_builds} builds a run): "
            f"{c['truenas_version']}")
    return builds, moved


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tracked", default=tt.DEFAULT_PATH)
    ap.add_argument("--kernel-map", default=".github/kernel-map.json")
    ap.add_argument("--tag-prefix", required=True)
    ap.add_argument("--driver", required=True)
    ap.add_argument("--inflight",
                    help="titles of queued or running build.yml runs, one per line")
    ap.add_argument("--failed",
                    help="titles of build.yml runs that failed recently, one per line")
    ap.add_argument("--max-builds", type=int, default=4)
    ap.add_argument("--today", type=datetime.date.fromisoformat,
                    default=datetime.date.today())
    args = ap.parse_args(argv)

    try:
        releases = read_releases(sys.stdin.read())
    except ValueError as e:
        print(f"::error title=plan-stable-builds::releases: {e}", file=sys.stderr)
        return 1
    tracked = tt.load(args.tracked)
    try:
        kernel_map = json.loads(Path(args.kernel_map).read_text())
    except FileNotFoundError:
        kernel_map = {}
    def lines(path):
        try:
            return Path(path).read_text().splitlines() if path else []
        except FileNotFoundError:
            return []

    try:
        root_html = fetch(ROOT)
    except Exception as e:
        print(f"::warning title=TrueNAS listing::cannot read {ROOT} ({e}); "
              "no new train adoption this run", file=sys.stderr)
        root_html = ""

    builds, moved = plan(tracked, kernel_map, releases, args.tag_prefix,
                         args.driver, root_html, args.today, args.max_builds,
                         inflight=lines(args.inflight),
                         failed=lines(args.failed))
    if moved:
        tt.dump(tracked, args.tracked)
    print(f"builds={json.dumps(builds)}")
    print(f"trains_changed={'true' if moved else 'false'}")
    print(f"summary={', '.join(moved)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
