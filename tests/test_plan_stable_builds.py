"""Unit tests for .github/scripts/plan-stable-builds.py.

The planner decides which stable builds check-releases.yml dispatches. Its
coverage rules must stay in lockstep with install.sh's release selection, so
both test against the shared release fixtures. Listings, mtrees and ISO
checks go through injected functions: no network access.
"""
import datetime
import importlib.util
import io
import json
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from release_fixtures import release

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"
spec = importlib.util.spec_from_file_location("plan_stable_builds",
                                              SCRIPTS / "plan-stable-builds.py")
psb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(psb)
tt = sys.modules["truenas_trains"]

K93 = "6.12.93-production+truenas"
K120 = "6.12.120-production+truenas"
K65 = "6.18.65-production+truenas"
K67 = "6.18.67-production+truenas"
TODAY = datetime.date(2026, 12, 17)
ROOT = psb.ROOT


def run_coverage(releases, kver=K93, driver="4.21.0", version="25.10.6"):
    """The covering tag for kver on version's train, or ''."""
    return psb.covering_release(releases, tt.train_key(version), kver,
                                "hailo", driver) or ""


def tracked():
    return {"truenas_trains": [
        {"version": "27.0.1", "dir_url": f"{ROOT}TrueNAS-27/",
         "runner": "ubuntu-24.04"},
        {"codename": "Goldeye", "version": "25.10.9",
         "dir_url": f"{ROOT}TrueNAS-SCALE-Goldeye/", "runner": "ubuntu-22.04",
         "supported_until": "2028-12-08"}],
        "truenas_preview": {"version": "28.0.0-BETA.1", "runner": "ubuntu-26.04",
                            "channel_url": "https://iso.sys.truenas.net/TrueNAS-28-BETA/"},
        "hailo": {"driver": "4.21.0"}}


def root_iso(major, version):
    return f'<a href="TrueNAS-{major}/{version}/TrueNAS-{version}.iso">iso</a>\n'


ROOT_HTML = (root_iso("27", "27.0.0") + root_iso("27", "27.0.1")
             + '<a href="TrueNAS-27-RC/27.0.0-RC.1/TrueNAS-27.0.0-RC.1.iso">rc</a>\n'
             + '<a href="TrueNAS-27-Nightlies/TrueNAS-27.1.0-MASTER+1.iso">n</a>\n'
             + '<a href="TrueNAS-SCALE-Goldeye">Goldeye</a>\n')
GOLDEYE_LISTING = ('<a href="./25.10.8/?wrap=1">x</a>\n'
                   '<a href="./25.10.9/?wrap=1">x</a>\n')
T27_LISTING = ('<a href="./27.0.0/?wrap=1">x</a>\n'
               '<a href="./27.0.1/?wrap=1">x</a>\n')
KERNEL_MAP = {"trains": {
    "Goldeye": {"25.10.8": "6.12.113-production+truenas", "25.10.9": K120},
    "27": {"27.0.0": K65, "27.0.1": K67}}}
COVERED_GOLDEYE = [
    release("k6.12.113-hailo4.21.0-r49", "25.10.8", kver="6.12.113-production+truenas",
            prerelease=True),
    release("k6.12.120-hailo4.21.0-r50", "25.10.9", kver=K120, prerelease=True)]


class Net:
    """Injected fetch and exists, recording what was asked."""

    def __init__(self, pages=None, missing=()):
        self.pages = {f"{ROOT}TrueNAS-SCALE-Goldeye/": GOLDEYE_LISTING,
                      f"{ROOT}TrueNAS-27/": T27_LISTING}
        self.pages.update(pages or {})
        self.missing = set(missing)
        self.fetched = []

    def fetch(self, url):
        self.fetched.append(url)
        if url not in self.pages:
            raise OSError(f"HTTP 404 {url}")
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return page

    def exists(self, url):
        return url not in self.missing


def run_plan(releases, t=None, kernel_map=KERNEL_MAP, root_html=ROOT_HTML,
             net=None, inflight=(), failed=(), today=TODAY, max_builds=4,
             driver="4.21.0"):
    t = t if t is not None else tracked()
    net = net or Net()
    with redirect_stderr(io.StringIO()) as err:
        builds, moved = psb.plan(t, kernel_map, releases, "hailo", driver,
                                 root_html, today, max_builds,
                                 inflight=inflight, failed=failed,
                                 fetch=net.fetch, exists=net.exists)
    return builds, moved, t, err.getvalue()


def title(version, driver="4.21.0"):
    return f"Build {version} driver {driver}"


def versions(builds):
    return [b["truenas_version"] for b in builds]


class Coverage(unittest.TestCase):
    def test_release_covers_its_body_kernel(self):
        self.assertEqual(run_coverage([release("v25.10.5-hailo4.21.0-r40",
                                               "25.10.5", kver=K93)]),
                         "v25.10.5-hailo4.21.0-r40")

    def test_no_release_means_build(self):
        self.assertEqual(run_coverage([]), "")

    def test_other_kernel_means_build(self):
        self.assertEqual(run_coverage([release("v25.10.4-hailo4.21.0-r37", "25.10.4",
                                               kver="6.12.91-production+truenas")]), "")

    def test_other_driver_means_build(self):
        self.assertEqual(run_coverage([release("v25.10.5-hailo4.21.0-r40", "25.10.5",
                                               kver=K93)], driver="4.22.0"), "")

    def test_build_awaiting_its_test_covers(self):
        # A pending build is never built twice; deleting it forces a rebuild.
        self.assertEqual(run_coverage([release("v25.10.5-hailo4.21.0-r40", "25.10.5",
                                               kver=K93, prerelease=True)]),
                         "v25.10.5-hailo4.21.0-r40")

    def test_draft_covers(self):
        # build.yml keeps a draft whose publish failed; a rebuild would
        # duplicate it.
        self.assertEqual(run_coverage([release("v25.10.5-hailo4.21.0-r40", "25.10.5",
                                               kver=K93, draft=True)]),
                         "v25.10.5-hailo4.21.0-r40")

    def test_marker_for_another_train_still_covers(self):
        # Approval decides what installs, not what gets built: this build
        # exists for the train and waits for its own sign-off.
        self.assertEqual(run_coverage([release("k6.12.93-hailo4.21.0-r46", "25.10.5",
                                               kver=K93, trains=["25.04"])]),
                         "k6.12.93-hailo4.21.0-r46")

    def test_vtag_without_a_header_takes_its_train_from_the_tag(self):
        # A headerless v-tag still names its version, so it covers only its
        # own train (memryx's installer reads the train the same way).
        body = f"| Target kernel | `{K93}` |\n"
        rel = dict(release("v25.04.2-hailo4.21.0-r30", kver=K93), body=body)
        self.assertEqual(run_coverage([rel]), "")
        rel = dict(release("v25.10.5-hailo4.21.0-r40", kver=K93), body=body)
        self.assertEqual(run_coverage([rel]), "v25.10.5-hailo4.21.0-r40")


class PreviewExclusion(unittest.TestCase):
    def test_preview_tag_never_covers(self):
        self.assertEqual(run_coverage([release("v26.0.0-RC.1-hailo4.21.0-r44",
                                               "26.0.0-RC.1", kver=K93)],
                                      version="26.0.0"), "")

    def test_ktagged_preview_caught_by_body_header(self):
        self.assertEqual(run_coverage([release("k6.18.65-hailo4.21.0-r44",
                                               "27.0.0-RC.1", "27", kver=K65,
                                               trains=["27"])],
                                      kver=K65, version="27.0.0"), "")


class KtagFallback(unittest.TestCase):
    def test_promoted_ktag_with_lost_body_covers(self):
        rel = dict(release("k6.12.93-hailo4.21.0-r50"), body="")
        self.assertEqual(run_coverage([rel]), "k6.12.93-hailo4.21.0-r50")

    def test_unpromoted_ktag_with_lost_body_never_covers(self):
        # It cannot be told apart from a preview build; build to be safe.
        rel = dict(release("k6.12.93-hailo4.21.0-r50", prerelease=True), body="")
        self.assertEqual(run_coverage([rel]), "")

    def test_ktag_fallback_never_matches_other_short_kernel(self):
        rel = dict(release("k6.12.9-hailo4.21.0-r50"), body="")
        self.assertEqual(run_coverage([rel]), "")

    def test_body_row_overrides_ktag_on_mismatch(self):
        rel = release("k6.12.93-hailo4.21.0-r50", "25.10.3",
                      kver="6.12.33-production+truenas")
        self.assertEqual(run_coverage([rel]), "")


class TrainScope(unittest.TestCase):
    def test_other_train_same_kernel_never_covers(self):
        self.assertEqual(run_coverage([release("v25.04.2-hailo4.21.0-r30", "25.04.2",
                                               kver=K93)]), "")

    def test_same_train_other_version_covers(self):
        self.assertEqual(run_coverage([release("v25.10.5-hailo4.21.0-r40", "25.10.5",
                                               kver=K93)], version="25.10.6"),
                         "v25.10.5-hailo4.21.0-r40")

    def test_27_x_versions_share_a_train(self):
        self.assertEqual(run_coverage([release("k6.18.65-hailo4.21.0-r60", "27.0.0",
                                               "27", kver=K65)],
                                      kver=K65, version="27.1.0"),
                         "k6.18.65-hailo4.21.0-r60")

    def test_train_key_matches_the_installer(self):
        from test_release_selection import TrainKey
        for version, want in TrainKey.CASES.items():
            self.assertEqual(tt.train_key(version) or None, want, version)


class Pagination(unittest.TestCase):
    def test_concatenated_pages_are_merged(self):
        page1 = [release("v25.10.4-hailo4.21.0-r37", "25.10.4",
                         kver="6.12.91-production+truenas")]
        page2 = [release("v25.10.5-hailo4.21.0-r40", "25.10.5", kver=K93)]
        raw = json.dumps(page1) + "\n" + json.dumps(page2) + "\n"
        self.assertEqual(len(psb.read_releases(raw)), 2)

    def test_api_error_object_aborts(self):
        with self.assertRaises(ValueError):
            psb.read_releases(json.dumps({"message": "rate limited"}))


class Plan(unittest.TestCase):
    def test_2026_12_17(self):
        # 25.10 fully built, 27.0.1 waiting for its hardware test: only
        # 27.0.0's kernel needs a build.
        rels = COVERED_GOLDEYE + [release("k6.18.67-hailo4.21.0-r51", "27.0.1",
                                          "27", kver=K67, prerelease=True)]
        builds, moved, t, _ = run_plan(rels)
        self.assertEqual(builds, [{
            "truenas_version": "27.0.0", "train_name": "27",
            "runner": "ubuntu-24.04",
            "iso_url": f"{ROOT}TrueNAS-27/27.0.0/TrueNAS-27.0.0.iso"}])
        self.assertEqual(moved, [])
        self.assertEqual(t, tracked())

    def test_draft_covers_but_is_reported(self):
        # A rebuild would duplicate the draft, but nothing installs it until
        # someone publishes it, so every run says so.
        rels = COVERED_GOLDEYE + [release("k6.18.67-hailo4.21.0-r51", "27.0.1",
                                          "27", kver=K67, draft=True)]
        builds, _, _, err = run_plan(rels)
        self.assertEqual(versions(builds), ["27.0.0"])
        self.assertIn("::warning title=Unpublished build::"
                      "k6.18.67-hailo4.21.0-r51", err)
        self.assertEqual(err.count("Unpublished build"), 1)

    def test_codename_train_builds_with_its_own_dir_and_runner(self):
        builds, _, _, _ = run_plan([release("k6.18.65-hailo4.21.0-r52", "27.0.0", "27",
                                            kver=K65),
                                    release("k6.18.67-hailo4.21.0-r51", "27.0.1", "27",
                                            kver=K67)])
        self.assertEqual(versions(builds), ["25.10.9", "25.10.8"])
        self.assertEqual(builds[0]["train_name"], "Goldeye")
        self.assertEqual(builds[0]["runner"], "ubuntu-22.04")
        self.assertEqual(builds[0]["iso_url"],
                         f"{ROOT}TrueNAS-SCALE-Goldeye/25.10.9/TrueNAS-SCALE-25.10.9.iso")

    def test_newest_version_of_a_shared_kernel_is_built(self):
        kmap = {"trains": {"Goldeye": {"25.10.8": K120, "25.10.9": K120},
                           "27": KERNEL_MAP["trains"]["27"]}}
        builds, _, _, _ = run_plan([], kernel_map=kmap)
        self.assertIn("25.10.9", versions(builds))
        self.assertNotIn("25.10.8", versions(builds))

    def test_order_and_cap(self):
        builds, _, _, err = run_plan([], max_builds=3)
        self.assertEqual(versions(builds), ["27.0.1", "27.0.0", "25.10.9"])
        self.assertIn("Deferred to the next run", err)
        self.assertIn("25.10.8", err)

    def test_driver_bump_rebuilds_every_kernel(self):
        builds, _, _, _ = run_plan(COVERED_GOLDEYE, driver="4.22.0")
        self.assertEqual(versions(builds), ["27.0.1", "27.0.0", "25.10.9", "25.10.8"])

    def test_missing_iso_waits(self):
        net = Net(missing={f"{ROOT}TrueNAS-27/27.0.1/TrueNAS-27.0.1.iso.sha256"})
        builds, _, _, err = run_plan(COVERED_GOLDEYE, net=net)
        self.assertEqual(versions(builds), ["27.0.0"])
        self.assertIn("not published yet", err)

    def test_older_version_of_a_kernel_stands_in_for_an_unpublished_one(self):
        listing = GOLDEYE_LISTING + '<a href="./25.10.9.1/?wrap=1">x</a>\n'
        kmap = {"trains": dict(KERNEL_MAP["trains"],
                               Goldeye=dict(KERNEL_MAP["trains"]["Goldeye"],
                                            **{"25.10.9.1": K120}))}
        net = Net(pages={f"{ROOT}TrueNAS-SCALE-Goldeye/": listing},
                  missing={f"{ROOT}TrueNAS-SCALE-Goldeye/25.10.9.1/"
                           "TrueNAS-SCALE-25.10.9.1.iso"})
        builds, moved, t, err = run_plan(COVERED_GOLDEYE[:1] + [
            release("k6.18.65-hailo4.21.0-r52", "27.0.0", "27", kver=K65),
            release("k6.18.67-hailo4.21.0-r51", "27.0.1", "27", kver=K67)],
            kernel_map=kmap, net=net)
        self.assertEqual(versions(builds), ["25.10.9"])
        self.assertIn("25.10.9 ships the same kernel", err)
        self.assertEqual(moved, [])
        self.assertEqual(tt.entry_for_version(t, "25.10.9")["version"], "25.10.9")

    def test_build_in_flight_covers_its_kernel(self):
        builds, _, _, _ = run_plan(COVERED_GOLDEYE, inflight=[title("27.0.1")])
        self.assertEqual(versions(builds), ["27.0.0"])

    def test_build_in_flight_for_another_driver_does_not_cover(self):
        builds, _, _, _ = run_plan(COVERED_GOLDEYE,
                                   inflight=[title("27.0.1", "4.20.0")])
        self.assertEqual(versions(builds), ["27.0.1", "27.0.0"])

    def test_build_in_flight_on_another_train_does_not_cover(self):
        # Two trains shipping one kernel string: the installer never serves
        # one train's build on the other.
        kmap = {"trains": {"Goldeye": {"25.10.8": K67, "25.10.9": K120},
                           "27": KERNEL_MAP["trains"]["27"]}}
        builds, _, _, _ = run_plan([release("k6.12.120-hailo4.21.0-r50", "25.10.9",
                                            kver=K120)],
                                   kernel_map=kmap, inflight=[title("27.0.1")])
        self.assertEqual(versions(builds), ["27.0.0", "25.10.8"])

    def test_recently_failed_build_is_not_retried(self):
        builds, _, _, err = run_plan(COVERED_GOLDEYE, failed=[title("27.0.1")])
        self.assertEqual(versions(builds), ["27.0.0"])
        self.assertIn("::warning title=Build failing", err)

    def test_failed_build_does_not_take_a_slot(self):
        builds, _, _, _ = run_plan([], failed=[title("27.0.1"), title("27.0.0")],
                                   max_builds=2)
        self.assertEqual(versions(builds), ["25.10.9", "25.10.8"])

    def test_unknown_kernel_is_built_once_with_a_warning(self):
        listing = GOLDEYE_LISTING + '<a href="./25.10.9.1/?wrap=1">x</a>\n'
        net = Net(pages={f"{ROOT}TrueNAS-SCALE-Goldeye/": listing})
        builds, _, _, err = run_plan(COVERED_GOLDEYE + [
            release("k6.18.65-hailo4.21.0-r52", "27.0.0", "27", kver=K65),
            release("k6.18.67-hailo4.21.0-r51", "27.0.1", "27", kver=K67)], net=net)
        self.assertEqual(versions(builds), ["25.10.9.1"])
        self.assertIn("::warning title=Kernel unknown::25.10.9.1", err)

    def test_unknown_kernel_covered_by_its_own_release(self):
        listing = GOLDEYE_LISTING + '<a href="./25.10.9.1/?wrap=1">x</a>\n'
        net = Net(pages={f"{ROOT}TrueNAS-SCALE-Goldeye/": listing})
        rels = COVERED_GOLDEYE + [
            release("k6.18.65-hailo4.21.0-r52", "27.0.0", "27", kver=K65),
            release("k6.18.67-hailo4.21.0-r51", "27.0.1", "27", kver=K67),
            release("k6.12.121-hailo4.21.0-r53", "25.10.9.1",
                    kver="6.12.121-production+truenas", prerelease=True)]
        builds, _, _, _ = run_plan(rels, net=net)
        self.assertEqual(builds, [])

    def test_versions_come_from_the_directory_listing(self):
        # The root page is only used to adopt new majors.
        builds, _, _, _ = run_plan(COVERED_GOLDEYE,
                                   root_html=root_iso("27", "27.0.1"))
        self.assertEqual(versions(builds), ["27.0.1", "27.0.0"])

    def test_mtree_fallback_when_the_map_lags(self):
        kmap = {"trains": {"Goldeye": KERNEL_MAP["trains"]["Goldeye"]}}
        net = Net(pages={
            f"{ROOT}TrueNAS-27/27.0.0/rootfs.mtree": f"./usr/lib/modules/{K65} type=dir\n",
            f"{ROOT}TrueNAS-27/27.0.1/rootfs.mtree": f"./usr/lib/modules/{K67} type=dir\n"})
        builds, _, _, _ = run_plan(COVERED_GOLDEYE, kernel_map=kmap, net=net)
        self.assertEqual(versions(builds), ["27.0.1", "27.0.0"])

    def test_listing_failure_skips_one_train_only(self):
        net = Net(pages={f"{ROOT}TrueNAS-SCALE-Goldeye/": OSError("timeout")})
        builds, _, _, err = run_plan([], net=net)
        self.assertEqual(versions(builds), ["27.0.1", "27.0.0"])
        self.assertIn("::warning", err)

    def test_end_of_support_train_gets_nothing(self):
        builds, _, _, err = run_plan([], today=datetime.date(2028, 12, 9))
        self.assertEqual(versions(builds), ["27.0.1", "27.0.0"])
        self.assertIn("end of support", err)

    def test_tracked_version_moves_forward_only(self):
        listing = GOLDEYE_LISTING + '<a href="./25.10.10/?wrap=1">x</a>\n'
        kmap = {"trains": dict(KERNEL_MAP["trains"],
                               Goldeye=dict(KERNEL_MAP["trains"]["Goldeye"],
                                            **{"25.10.10": K120}))}
        net = Net(pages={f"{ROOT}TrueNAS-SCALE-Goldeye/": listing})
        _, moved, t, _ = run_plan(COVERED_GOLDEYE, kernel_map=kmap, net=net)
        self.assertEqual(moved, ["TrueNAS 25.10.10"])
        self.assertEqual(tt.entry_for_version(t, "25.10.10")["version"], "25.10.10")

    def test_tracked_version_waits_for_its_iso(self):
        listing = T27_LISTING + '<a href="./27.0.2/?wrap=1">x</a>\n'
        net = Net(pages={f"{ROOT}TrueNAS-27/": listing},
                  missing={f"{ROOT}TrueNAS-27/27.0.2/TrueNAS-27.0.2.iso"})
        _, moved, t, err = run_plan(COVERED_GOLDEYE, net=net)
        self.assertEqual(moved, [])
        self.assertEqual(t, tracked())
        self.assertIn("27.0.2: listed, ISO not published yet", err)

    def test_tracked_version_skips_to_the_newest_published(self):
        listing = (T27_LISTING + '<a href="./27.0.2/?wrap=1">x</a>\n'
                   '<a href="./27.0.3/?wrap=1">x</a>\n')
        net = Net(pages={f"{ROOT}TrueNAS-27/": listing},
                  missing={f"{ROOT}TrueNAS-27/27.0.3/TrueNAS-27.0.3.iso.sha256"})
        _, moved, t, _ = run_plan(COVERED_GOLDEYE, net=net)
        self.assertEqual(moved, ["TrueNAS 27.0.2"])
        self.assertEqual(tt.entry_for_version(t, "27.0.2")["version"], "27.0.2")

    def test_untracked_version_dirs_are_ignored(self):
        listing = GOLDEYE_LISTING + '<a href="./25.04.2/?wrap=1">x</a>\n'
        net = Net(pages={f"{ROOT}TrueNAS-SCALE-Goldeye/": listing})
        builds, _, _, _ = run_plan([], net=net)
        self.assertNotIn("25.04.2", versions(builds))


class Adoption(unittest.TestCase):
    ROOT_28 = ROOT_HTML + root_iso("28", "28.0.0")

    def test_new_major_is_adopted_with_the_preview_runner(self):
        kmap = {"trains": dict(KERNEL_MAP["trains"],
                               **{"28": {"28.0.0": "6.24.1-production+truenas"}})}
        net = Net(pages={f"{ROOT}TrueNAS-28/": '<a href="./28.0.0/?wrap=1">x</a>\n'})
        builds, moved, t, err = run_plan([], root_html=self.ROOT_28, kernel_map=kmap,
                                         net=net)
        entry = tt.entry_for_version(t, "28.0.0")
        self.assertEqual(entry, {"version": "28.0.0",
                                 "dir_url": f"{ROOT}TrueNAS-28/",
                                 "runner": "ubuntu-26.04"})
        self.assertIs(t["truenas_trains"][0], entry)
        self.assertEqual(tt.entry_for_version(t, "27.0.1")["supported_until"],
                         "2028-12-17")
        self.assertEqual(moved[0], "TrueNAS 28 (new train)")
        self.assertIn("::notice title=TrueNAS train adopted", err)
        self.assertEqual(versions(builds)[0], "28.0.0")

    def test_preview_on_another_major_blocks_adoption(self):
        t = tracked()
        t["truenas_preview"]["version"] = "27.0.0-RC.1"
        _, moved, t, err = run_plan([], t=t, root_html=self.ROOT_28)
        self.assertEqual(moved, [])
        self.assertIsNone(tt.entry_for_version(t, "28.0.0"))
        self.assertNotIn("supported_until", t["truenas_trains"][0])
        self.assertIn("::error title=TrueNAS train not adopted::TrueNAS 28", err)

    def test_existing_supported_until_is_kept(self):
        t = tracked()
        t["truenas_trains"][0]["supported_until"] = "2027-06-30"
        _, _, t, _ = run_plan([], t=t, root_html=self.ROOT_28)
        self.assertEqual(tt.entry_for_version(t, "27.0.1")["supported_until"],
                         "2027-06-30")

    def test_previews_nightlies_and_codename_dirs_are_not_adopted(self):
        html = (ROOT_HTML
                + '<a href="TrueNAS-28-BETA/28.0.0-BETA.1/TrueNAS-28.0.0-BETA.1.iso">b</a>\n'
                + '<a href="TrueNAS-28-Nightlies/TrueNAS-28.0.0-MASTER+1.iso">n</a>\n'
                + '<a href="TrueNAS-28/">dir without an ISO yet</a>\n')
        _, moved, t, _ = run_plan([], root_html=html)
        self.assertEqual(moved, [])
        self.assertEqual(len(t["truenas_trains"]), 2)

    def test_empty_root_index_adopts_nothing_and_lists_dirs(self):
        net = Net(pages={f"{ROOT}TrueNAS-27/": '<a href="./27.0.1/?wrap=1">x</a>\n'})
        builds, moved, _, _ = run_plan([], root_html="", net=net)
        self.assertEqual(moved, [])
        self.assertIn("27.0.1", versions(builds))

    def test_two_years_after_a_leap_day(self):
        self.assertEqual(psb.two_years_after(datetime.date(2028, 2, 29)),
                         datetime.date(2030, 2, 28))


class InflightTitles(unittest.TestCase):
    def test_reads_build_run_names_for_this_driver(self):
        titles = ["Build 27.0.1 driver 4.21.0", "Build 27.0.0 driver 4.20.0",
                  "Build 25.10.9 driver 4.21.0", "Check for New Releases"]
        self.assertEqual(psb.titled_versions(titles, "4.21.0"),
                         {"27.0.1", "25.10.9"})

    def test_title_format_matches_build_yml(self):
        build_yml = (SCRIPTS.parents[0] / "workflows" / "build.yml").read_text()
        self.assertIn("run-name: Build ${{ inputs.truenas_version }} "
                      "driver ${{ inputs.hailo_driver_version }}",
                      build_yml)


if __name__ == "__main__":
    unittest.main()
