import os
import re
import subprocess
import textwrap
import unittest

WORKFLOW = os.path.join(os.path.dirname(__file__), "..", "..", ".github", "workflows", "image-vulnerability-scan.yaml")


def first_step():
    """Return the text of the first step of the scan job."""
    with open(WORKFLOW, encoding="utf-8") as handle:
        scan = handle.read().split("\n  scan:\n", 1)[1]
    return scan.split("\n    steps:\n", 1)[1].split("\n\n", 1)[0]


class GuardTest(unittest.TestCase):
    def run_guard(self, visibility):
        script = textwrap.dedent(first_step().split("run: |\n", 1)[1])
        return subprocess.run(
            ["bash", "-e", "-c", script], env={**os.environ, "VISIBILITY": visibility}, capture_output=True, text=True
        )

    def test_is_the_first_step_of_the_scan_job(self):
        step = first_step()
        self.assertIn("name: Refuse a public caller", step)
        self.assertIn("VISIBILITY: ${{ github.repository_visibility }}", step)
        self.assertIsNone(re.search(r"^\s+(if|continue-on-error):", step, re.M))

    def test_passes_a_private_or_internal_caller(self):
        for visibility in ("private", "internal"):
            self.assertEqual(self.run_guard(visibility).returncode, 0, visibility)

    def test_fails_any_other_caller(self):
        for visibility in ("public", "", "Private", "private | internal", "*"):
            result = self.run_guard(visibility)
            self.assertEqual(result.returncode, 1, visibility)
            self.assertIn("::error::", result.stdout)


if __name__ == "__main__":
    unittest.main()
