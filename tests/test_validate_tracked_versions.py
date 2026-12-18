"""Unit tests for .github/scripts/validate-tracked-versions.sh."""
import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "validate-tracked-versions.sh"
REAL = json.loads((ROOT / ".github" / "tracked-versions.json").read_text())


def validate(data):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(data, f)
    return subprocess.run([str(SCRIPT), f.name], capture_output=True, text=True)


def mutated(fn):
    data = copy.deepcopy(REAL)
    fn(data)
    return data


def train(data, codename=None):
    return next(t for t in data["truenas_trains"]
                if t.get("codename") == codename)


class Validator(unittest.TestCase):
    def assertRejected(self, fn, needle):
        p = validate(mutated(fn))
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn(needle, p.stderr)

    def test_checked_in_file_passes(self):
        p = subprocess.run([str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("tracked-versions OK", p.stdout)

    def test_old_single_train_shape(self):
        self.assertRejected(lambda d: d.update(truenas={"version": "25.10.9"}),
                            "truenas_trains")

    def test_empty_train_list(self):
        self.assertRejected(lambda d: d.update(truenas_trains=[]), "non-empty")

    def test_preview_version_as_a_train(self):
        self.assertRejected(lambda d: train(d).update(version="27.0.1-RC.1"),
                            "final release")

    def test_duplicate_train(self):
        self.assertRejected(lambda d: d["truenas_trains"].append(
            dict(train(d), version="27.0.0")), "duplicates")

    def test_dir_outside_download_root(self):
        self.assertRejected(lambda d: train(d).update(
            dir_url="https://iso.sys.truenas.net/TrueNAS-27/"), "dir_url")

    def test_dir_of_another_major(self):
        self.assertRejected(lambda d: train(d).update(
            dir_url="https://download.truenas.com/TrueNAS-26/"), "TrueNAS-27/")

    def test_codename_from_26_on(self):
        self.assertRejected(lambda d: train(d).update(codename="Halfmoon"),
                            "codename")

    def test_codename_dir_mismatch(self):
        self.assertRejected(lambda d: train(d, "Goldeye").update(
            dir_url="https://download.truenas.com/TrueNAS-SCALE-Fangtooth/"),
            "TrueNAS-SCALE-Goldeye")

    def test_missing_runner(self):
        self.assertRejected(lambda d: train(d).pop("runner"), "runner")

    def test_bad_supported_until(self):
        self.assertRejected(lambda d: train(d, "Goldeye").update(
            supported_until="Dec 2028"), "supported_until")

    def test_unknown_key(self):
        self.assertRejected(lambda d: train(d).update(train="27"), "unknown")

    def test_preview_train_field_removed(self):
        self.assertRejected(lambda d: d["truenas_preview"].update(train="Halfmoon"),
                            "truenas_preview.train")

    def test_firmware_sha_rejected(self):
        self.assertRejected(lambda d: d["hailo"].update(firmware_sha256="x"),
                            "firmware_sha256")


if __name__ == "__main__":
    unittest.main()
