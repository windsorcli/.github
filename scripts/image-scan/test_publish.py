import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import publish


def row(**changes):
    base = {
        "image": "docker.io/openebs/kubectl",
        "tag": "1.0.0",
        "id": "CVE-2025-48384",
        "package": "git",
        "severity": "High",
        "kev": True,
        "fix": ["2.0"],
        "removedBy": [],
        "refs": ["main"],
    }
    base.update(changes)
    return base


def data(*rows):
    return publish.checked(
        {
            "findings": list(rows),
            "refs": ["main"],
            "notScanned": [],
            "scanDate": "2026-01-01T00:00:00Z",
            "dbBuilt": "2026-01-01T00:00:00Z",
            "grypeVersion": "0.124.0",
        }
    )


class FakeGitHub:
    def __init__(self, issues=()):
        self.issues = list(issues)
        self.writes = []

    def __call__(self, path, *arguments, payload=None):
        if payload is None:
            return [self.issues]
        self.writes.append(payload)
        number = int(path.rsplit("/", 1)[1]) if "-X" in arguments and "PATCH" in arguments else len(self.issues) + 1
        issue = {"number": number, "html_url": f"https://github.com/o/r/issues/{number}", "user": {"login": publish.AUTHOR}}
        issue.update(payload)
        self.issues = [i for i in self.issues if i["number"] != number] + [issue]
        return issue


class PublishTest(unittest.TestCase):
    def run_publish(self, github, rows, webhook="https://hooks.example", post=None, scanned="o/r"):
        with mock.patch.object(publish, "gh", github), mock.patch.object(publish, "post", post or mock.Mock()) as sent:
            publish.publish(data(*rows), "o/r", scanned, "https://github.com/o/r/actions/runs/1", webhook)
        return sent

    def test_posts_only_new_findings(self):
        github = FakeGitHub()
        self.assertEqual(self.run_publish(github, [row()]).call_count, 1)
        self.assertEqual(self.run_publish(github, [row(tag="1.0.1")]).call_count, 0)
        sent = self.run_publish(github, [row(), row(id="CVE-2", removedBy=["1.0.2"])])
        text = sent.call_args.args[1]
        self.assertIn("1 new", text)
        self.assertIn("removed by tag 1.0.2", text)

    def test_finding_that_goes_and_returns_is_not_new(self):
        github = FakeGitHub()
        self.run_publish(github, [row()])
        self.run_publish(github, [])
        self.assertEqual(self.run_publish(github, [row()]).call_count, 0)
        self.assertEqual(github.writes[-1]["state"], "open")

    def test_nothing_without_findings_or_issue(self):
        github = FakeGitHub()
        self.run_publish(github, [])
        self.assertEqual(github.writes, [])

    def test_each_scanned_repo_has_its_own_issue(self):
        github = FakeGitHub()
        self.run_publish(github, [row()], scanned="o/core")
        sent = self.run_publish(github, [row()], scanned="o/core-two")
        self.assertIn("o/core-two: 1 new", sent.call_args.args[1])
        self.assertEqual(
            [i["title"] for i in github.issues],
            ["Image vulnerability findings: o/core", "Image vulnerability findings: o/core-two"],
        )
        self.run_publish(github, [row()], scanned="o/core")
        self.assertEqual(len(github.issues), 2)

    def old_issue(self, number=7):
        body = publish.OLD_MARKER + "\n<!-- seen:" + publish.key(publish.merged(data(row())["findings"])[0]) + " -->"
        return {"number": number, "body": body, "user": {"login": publish.AUTHOR}}

    def test_takes_over_the_old_issue_of_a_repo_that_scans_itself(self):
        github = FakeGitHub([self.old_issue()])
        sent = self.run_publish(github, [row()])
        self.assertEqual(sent.call_count, 0)
        self.assertEqual([i["number"] for i in github.issues], [7])
        self.assertTrue(github.issues[0]["body"].startswith(publish.MARKER.format("o/r")))

    def test_leaves_the_old_issue_when_another_repo_is_scanned(self):
        github = FakeGitHub([self.old_issue()])
        with mock.patch.object(publish, "gh", github):
            self.assertIsNone(publish.find_issue("o/r", "o/core"))

    def test_the_case_of_a_repository_name_makes_no_new_issue(self):
        github = FakeGitHub()
        self.run_publish(github, [row()], scanned="o/Core")
        sent = self.run_publish(github, [row()], scanned="o/core")
        self.assertEqual(sent.call_count, 0)
        self.assertEqual(len(github.issues), 1)

    def test_dry_run_needs_no_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "findings.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(dict(data(row()), notScanned=[]), handle)
            output = io.StringIO()
            with mock.patch.dict(os.environ, clear=True), contextlib.redirect_stdout(output):
                self.assertEqual(publish.main([path, "--run-url", "u", "--dry-run"]), 0)
        self.assertIn(publish.MARKER.format("owner/name"), output.getvalue())

    def test_the_issue_goes_into_the_calling_repo(self):
        calls = []

        def github(path, *arguments, payload=None):
            calls.append(path)
            return [[]] if payload is None else {"number": 1, "html_url": "u"}

        self.run_publish(github, [row()], scanned="o/core")
        self.assertTrue(all(path.startswith("repos/o/r/") for path in calls), calls)

    def test_refuses_a_repository_that_is_not_owner_and_name(self):
        for bad in ("core", "o/r -->", "o/r/x", ""):
            with self.assertRaises(publish.BadInput, msg=bad):
                publish.check(bad, "repository")

    def test_ignores_an_issue_of_another_author(self):
        github = FakeGitHub([{"number": 7, "body": publish.MARKER.format("o/r"), "user": {"login": "someone"}}])
        with mock.patch.object(publish, "gh", github):
            self.assertIsNone(publish.find_issue("o/r", "o/r"))

    def test_failed_post_is_not_recorded(self):
        github = FakeGitHub()
        with self.assertRaises(SystemExit) as raised:
            self.run_publish(github, [row()], post=mock.Mock(side_effect=OSError("https://hooks.example")))
        self.assertNotIn("hooks.example", str(raised.exception))
        self.assertEqual(publish.seen_keys(github.writes[-1]["body"]), [])

    def test_no_webhook_records_nothing(self):
        github = FakeGitHub()
        self.run_publish(github, [row()], webhook="")
        self.assertEqual(publish.seen_keys(github.writes[-1]["body"]), [])

    def test_newer_tag_rows_come_first(self):
        body = publish.render(data(row(id="CVE-A"), row(id="CVE-Z", removedBy=["1.1.0"])), "o/r", [], "u")
        self.assertLess(body.index("CVE-Z"), body.index("CVE-A"))

    def test_packages_of_one_id_are_one_finding(self):
        rows = data(row(removedBy=["1.1.0"]), row(package="git-man", removedBy=[]))["findings"]
        (finding,) = publish.merged(rows)
        self.assertEqual(finding["removedBy"], [])

    def test_known_exploited_rows_come_before_other_rows(self):
        other = row(image="docker.io/a/a", id="CVE-CRITICAL", severity="Critical", kev=False)
        exploited = row(image="docker.io/z/z", id="CVE-KEV")
        body = publish.render(data(other, exploited), "o/r", [], "u")
        self.assertLess(body.index("CVE-KEV"), body.index("CVE-CRITICAL"))

    def test_body_fits_the_issue_limit(self):
        rows = [row(id=f"CVE-2026-{n:06}") for n in range(6000)]
        body = publish.render(data(*rows), "o/r", ["a" * 12] * 5000, "u")
        self.assertLess(len(body), 65536)
        self.assertIn("more findings are in the full report", body)

    def test_refuses_values_that_could_add_markup(self):
        for change in (
            {"package": "a`|<b>"},
            {"image": "x\n@everyone"},
            {"id": "CVE-1 @team"},
            {"removedBy": ["1.0<x>"]},
            {"severity": "Severe"},
        ):
            with self.assertRaises(publish.BadInput, msg=change):
                data(row(**change))


if __name__ == "__main__":
    unittest.main()
