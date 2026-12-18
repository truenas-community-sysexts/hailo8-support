"""Unit tests for .github/scripts/truenas_trains.py."""
import datetime
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / ".github" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import truenas_trains as tt  # noqa: E402

TRACKED = {"truenas_trains": [
    {"version": "27.0.1", "dir_url": "https://download.truenas.com/TrueNAS-27/",
     "runner": "ubuntu-24.04"},
    {"codename": "Goldeye", "version": "25.10.9",
     "dir_url": "https://download.truenas.com/TrueNAS-SCALE-Goldeye/",
     "runner": "ubuntu-22.04", "supported_until": "2028-12-08"},
]}
T27, GOLDEYE = TRACKED["truenas_trains"]


def cli(*args, tracked=TRACKED):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(tracked, f)
    return subprocess.run(["python3", str(SCRIPTS / "truenas_trains.py"),
                           *args, f.name], capture_output=True, text=True)


class TrainKey(unittest.TestCase):
    def test_the_installers_rule(self):
        self.assertEqual(tt.train_key("25.10.3.1"), "25.10")
        self.assertEqual(tt.train_key("27.0.1"), "27")
        self.assertEqual(tt.train_key("27.0.0-RC.1"), "27")
        self.assertEqual(tt.train_key("26.0.0-BETA.3"), "26")
        self.assertEqual(tt.train_key("x"), "")

    def test_key_order(self):
        self.assertLess(tt.key_order("25.4"), tt.key_order("25.10"))
        self.assertLess(tt.key_order("25.10"), tt.key_order("27"))


class Urls(unittest.TestCase):
    def test_iso_name_follows_the_layout(self):
        self.assertEqual(tt.iso_url(T27, "27.0.1"),
                         "https://download.truenas.com/TrueNAS-27/27.0.1/TrueNAS-27.0.1.iso")
        self.assertEqual(tt.iso_url(GOLDEYE, "25.10.9"),
                         "https://download.truenas.com/TrueNAS-SCALE-Goldeye/25.10.9/TrueNAS-SCALE-25.10.9.iso")

    def test_mtree_url(self):
        self.assertEqual(tt.mtree_url(T27, "27.0.0"),
                         "https://download.truenas.com/TrueNAS-27/27.0.0/rootfs.mtree")

    def test_display_name(self):
        self.assertEqual(tt.display_name(T27), "27")
        self.assertEqual(tt.display_name(GOLDEYE), "Goldeye")


class Lookup(unittest.TestCase):
    def test_entry_for_version(self):
        self.assertIs(tt.entry_for_version(TRACKED, "27.0.2"), T27)
        self.assertIs(tt.entry_for_version(TRACKED, "25.10.10"), GOLDEYE)
        self.assertIsNone(tt.entry_for_version(TRACKED, "25.04.2.6"))
        self.assertIsNone(tt.entry_for_version(TRACKED, ""))

    def test_newest_entry(self):
        self.assertIs(tt.newest_entry(TRACKED), T27)
        self.assertIsNone(tt.newest_entry({}))

    def test_supported_through_its_last_day(self):
        self.assertTrue(tt.supported(GOLDEYE, datetime.date(2028, 12, 8)))
        self.assertFalse(tt.supported(GOLDEYE, datetime.date(2028, 12, 9)))
        self.assertTrue(tt.supported(T27, datetime.date(2099, 1, 1)))


class Cli(unittest.TestCase):
    def test_resolve_a_tracked_version(self):
        p = cli("resolve", "27.0.1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines(), [
            "iso_url=https://download.truenas.com/TrueNAS-27/27.0.1/TrueNAS-27.0.1.iso",
            "runner=ubuntu-24.04", "train_name=27"])

    def test_resolve_an_untracked_train_fails(self):
        p = cli("resolve", "25.04.2.6")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("::error", p.stderr)
        self.assertEqual(p.stdout, "")

    def test_resolve_refuses_a_preview_version(self):
        p = cli("resolve", "27.0.0-RC.1")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("iso_url", p.stderr)

    def test_train_name(self):
        self.assertEqual(cli("train-name", "25.10.9").stdout.strip(), "Goldeye")
        self.assertEqual(cli("train-name", "28.0.0-BETA.1").stdout.strip(), "28")

    def test_newest(self):
        p = subprocess.run(["python3", str(SCRIPTS / "truenas_trains.py"),
                            "newest"], capture_output=True, text=True,
                           cwd=SCRIPTS.parents[1])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout.strip(), r"^\d+(\.\d+)+$")


class DumpFormat(unittest.TestCase):
    def test_round_trip_matches_the_checked_in_file(self):
        path = SCRIPTS.parents[0] / "tracked-versions.json"
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "t.json"
            tt.dump(tt.load(path), out)
            self.assertEqual(out.read_text(), path.read_text())


if __name__ == "__main__":
    unittest.main()
