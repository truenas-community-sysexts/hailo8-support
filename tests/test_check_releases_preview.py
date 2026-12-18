"""The preview dispatch values check-releases.yml computes after its write.

The last Python block of the "Update tracked-versions" step is extracted
verbatim and run against a tracked-versions file, so the test runs the code
the workflow runs."""
import json
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "check-releases.yml"
OPENER = """python3 - <<'PY' >> "$GITHUB_OUTPUT\""""


def preview_block():
    lines = WORKFLOW.read_text().splitlines()
    step = lines.index("      - name: Update tracked-versions")
    next_step = next(i for i in range(step + 1, len(lines))
                     if lines[i].strip().startswith("- name:"))
    start = max(i for i in range(step, next_step) if lines[i].strip() == OPENER)
    end = next(i for i in range(start + 1, len(lines))
               if lines[i].strip() == "PY")
    return textwrap.dedent("\n".join(lines[start + 1:end]))


def outputs(tracked):
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / ".github").mkdir()
        (Path(d) / ".github" / "scripts").symlink_to(ROOT / ".github" / "scripts")
        (Path(d) / ".github" / "tracked-versions.json").write_text(json.dumps(tracked))
        p = subprocess.run(["python3", "-"], input=preview_block(), cwd=d,
                           capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError(p.stderr)
    return dict(line.split("=", 1) for line in p.stdout.splitlines())


def tracked(preview):
    real = json.loads((ROOT / ".github" / "tracked-versions.json").read_text())
    real["truenas_preview"]["version"] = preview
    return real


class PreviewActive(unittest.TestCase):
    def test_rc_of_a_tracked_major_is_not_built(self):
        # 27 ships and is tracked; 27.0.0-RC.1 stays in the file until 28's
        # first beta, and a driver bump must not rebuild it.
        out = outputs(tracked("27.0.0-RC.1"))
        self.assertEqual(out["preview_active"], "false")
        self.assertEqual(out["preview_train"], "27")

    def test_beta_of_the_next_major_is_built(self):
        out = outputs(tracked("28.0.0-BETA.1"))
        self.assertEqual(out["preview_active"], "true")
        self.assertEqual(out["preview_iso_url"],
                         "https://iso.sys.truenas.net/TrueNAS-27-RC/28.0.0-BETA.1/"
                         "TrueNAS-28.0.0-BETA.1.iso")

    def test_dispatch_waits_for_it(self):
        text = WORKFLOW.read_text()
        step = text[text.index("- name: Trigger preview build"):]
        cond = step[:step.index("\n", step.index("if:"))]
        self.assertIn("steps.write.outputs.preview_active == 'true'", cond)


if __name__ == "__main__":
    unittest.main()
