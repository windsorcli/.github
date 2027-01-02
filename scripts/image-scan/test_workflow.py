import json
import os
import re
import subprocess
import textwrap
import unittest

WORKFLOW = os.path.join(os.path.dirname(__file__), "..", "..", ".github", "workflows", "image-vulnerability-scan.yaml")
RENOVATE = os.path.join(os.path.dirname(__file__), "..", "..", ".github", "renovate.json")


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


class CliPinTest(unittest.TestCase):
    # renovate_match applies the Renovate pattern that names a variable to the workflow.
    def renovate_match(self, variable):
        with open(WORKFLOW, encoding="utf-8") as handle:
            workflow = handle.read()
        with open(RENOVATE, encoding="utf-8") as handle:
            managers = json.load(handle)["customManagers"]
        patterns = [m for manager in managers for m in manager["matchStrings"] if variable in m]
        return re.search(patterns[0].replace("(?<", "(?P<"), workflow)

    # test_renovate_finds_the_cli_commit checks the pattern, because one that no longer matches
    # stops the updates with no error.
    def test_renovate_finds_the_cli_commit(self):
        match = self.renovate_match("WINDSOR_COMMIT")
        self.assertRegex(match.group("currentDigest"), r"^[a-f0-9]{40}$")
        self.assertEqual(match.group("currentValue"), "main")

    # test_renovate_finds_the_go_image checks the pattern for the same reason.
    def test_renovate_finds_the_go_image(self):
        match = self.renovate_match("GO_IMAGE")
        self.assertRegex(match.group("currentValue"), r"^\d+\.\d+\.\d+$")
        self.assertRegex(match.group("currentDigest"), r"^sha256:[a-f0-9]{64}$")


class ScanStepTest(unittest.TestCase):
    def arguments(self, scanned):
        """Run the scan step with a python3 that prints its arguments."""
        with open(WORKFLOW, encoding="utf-8") as handle:
            step = handle.read().split("\n      - name: Scan the images\n", 1)[1].split("\n\n", 1)[0]
        script = textwrap.dedent(step.split("run: |\n", 1)[1])
        environment = {
            **os.environ,
            **dict.fromkeys(["REFS", "CONTEXT", "ALL_ARTIFACTS"], "x"),
            "SCANNED_REPOSITORY": scanned,
            "CALLING_REPOSITORY": "o/caller",
            "GITHUB_WORKSPACE": "/w",
            "RUNNER_TEMP": "/t",
        }
        fake = 'python3() { printf "%s\\n" "$@"; }\n'
        result = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", fake + script], env=environment, capture_output=True, text=True, check=True
        )
        return result.stdout.split("\n")

    def test_another_repository_takes_the_vex_file_of_the_caller(self):
        arguments = self.arguments("o/core")
        self.assertEqual(arguments[arguments.index("--vex") + 1], "/w/.caller/security/vex/core.openvex.json")

    def test_the_calling_repository_takes_the_vex_file_of_each_ref(self):
        for scanned in ("o/caller", "O/Caller"):
            self.assertNotIn("--vex", self.arguments(scanned))


if __name__ == "__main__":
    unittest.main()
