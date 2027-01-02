import base64
import contextlib
import gzip
import io
import json
import os
import unittest
from unittest import mock

import alerts
from github import GitHubError
from fakes import ScriptTest, finding

PR = "repos/o/r/pulls/7"
SARIFS = "repos/o/r/code-scanning/sarifs"
BASE_SHA = "b" * 40


def open_prs(branch):
    return f"GET repos/o/r/pulls?state=open&head=o%3A{branch}&per_page=1"


class AlertsTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env |= {"HEAD_SHA": "c" * 40, "GITHUB_RUN_ID": "55", "GITHUB_RUN_ATTEMPT": "2"}
        self.set_base("main")
        for branch in ("main", "release/v1.2.x"):
            self.answers[open_prs(branch.replace("/", "%2F"))] = {"body": []}
            self.answers[f"GET repos/o/r/git/ref/heads/{branch}"] = {"body": {"object": {"sha": BASE_SHA}}}
        self.answers[f"POST {SARIFS}"] = {"body": {"id": "s1"}}
        self.answers[f"GET {SARIFS}/s1"] = {"body": {"processing_status": "complete"}}
        self.fault = finding(severity="pre_existing", summary="HIDDEN-1", failure_scenario="HIDDEN-2", security=True)
        self.fault["unclear"] = False

    def set_base(self, branch, head_repo="o/r"):
        base = {"ref": branch, "repo": {"default_branch": "main"}}
        self.answers[f"GET {PR}"] = {"body": {"base": base, "head": {"repo": {"full_name": head_repo}}}}

    def upload(self, *faults):
        (self.root / "private.json").write_text(json.dumps(faults))
        (self.root / "gh.log").unlink(missing_ok=True)
        return self.run_script("alerts.py", self.root / "private.json")

    def sent(self):
        """Returns the one upload of the last run, and its SARIF run."""
        (payload,) = [payload for method, path, payload in self.log("gh") if (method, path) == ("POST", SARIFS)]
        document = json.loads(gzip.decompress(base64.b64decode(payload["sarif"])))
        (run,) = document["runs"]
        return payload, run

    def assert_failed(self, done, message=alerts.FAILED):
        self.assertEqual((done.returncode, done.stdout, done.stderr), (1, f"::error::{message}\n", ""))

    def test_uploads_a_fault_for_the_base_branch(self):
        done = self.upload(self.fault)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, f"{alerts.DONE}\n", ""))
        payload, run = self.sent()
        self.assertEqual((payload["ref"], payload["commit_sha"]), ("refs/heads/main", BASE_SHA))
        self.assertEqual(run["tool"]["driver"]["name"], "Claude review")
        (result,) = run["results"]
        self.assertEqual(result["message"]["text"], "HIDDEN-1\n\nHow it fails: HIDDEN-2\n\n"
                         f"Found in the review of PR 7, at main.txt:2 of commit {'c' * 40}.")
        self.assertEqual(result["locations"][0]["physicalLocation"],
                         {"artifactLocation": {"uri": "main.txt"}, "region": {"startLine": 2}})

    def test_an_alert_says_when_the_check_failed(self):
        self.upload(self.fault | {"unclear": True}, self.fault)
        texts = [result["message"]["text"] for result in self.sent()[1]["results"]]
        self.assertEqual(["can be an ordinary bug" in text for text in texts], [True, False])

    def test_each_review_has_its_own_category(self):
        """One run can review two PRs, with a matrix in the caller."""
        categories = set()
        self.answers["GET repos/o/r/pulls/8"] = self.answers[f"GET {PR}"]
        for run, attempt, number in (("55", "1", "7"), ("55", "2", "7"), ("56", "1", "7"), ("55", "1", "8")):
            self.env |= {"GITHUB_RUN_ID": run, "GITHUB_RUN_ATTEMPT": attempt, "PR_NUMBER": number}
            self.upload(self.fault)
            categories.add(self.sent()[1]["automationDetails"]["id"])
        self.assertEqual(categories, {f"claude-review/{name}/" for name in ("55-1-7", "55-2-7", "56-1-7", "55-1-8")})

    def test_two_faults_on_a_line_are_two_alerts(self):
        self.upload(self.fault, self.fault | {"summary": "Another fault."})
        prints = {result["partialFingerprints"]["primaryLocationLineHash"] for result in self.sent()[1]["results"]}
        self.assertEqual(len(prints), 2)

    def test_the_run_looks_the_same_with_and_without_a_fault(self):
        seen = set()
        for faults in ([], [self.fault], [self.fault] * 3):
            done = self.upload(*faults)
            calls = [(method, path) for method, path, _ in self.log("gh")]
            self.assertEqual(len(self.sent()[1]["results"]), len(faults))
            seen.add((done.returncode, done.stdout, done.stderr, str(calls)))
        self.assertEqual(len(seen), 1)
        self.assertEqual(self.outputs(), {})
        self.assertFalse((self.root / "job-summary").exists())

    def test_a_failure_shows_no_fault(self):
        """GitHub can repeat the text of the request in its error."""
        good = dict(self.answers)
        failures = {
            "the PR": {f"GET {PR}": {"error": "HIDDEN"}},
            "the open PRs": {open_prs("main"): {"error": "HIDDEN"}},
            "the branch": {"GET repos/o/r/git/ref/heads/main": {"error": "HIDDEN"}},
            "a refused upload": {f"POST {SARIFS}": {"error": "HTTP 403: HIDDEN"}},
            "a wrong answer": {f"POST {SARIFS}": {"body": {"HIDDEN": 1}}},
            "a rejected file": {f"GET {SARIFS}/s1": {"body": {"processing_status": "failed", "errors": ["HIDDEN"]}}},
        }
        for name, answers in failures.items():
            with self.subTest(name):
                self.answers = good | answers
                self.assert_failed(self.upload(self.fault))
                self.assert_failed(self.upload())
        self.assertFalse((self.root / "job-summary").exists())
        self.answers = good
        (self.root / "private.json").write_text('["HIDDEN", ')
        self.assert_failed(self.run_script("alerts.py", self.root / "private.json"))
        (self.root / "private.json").write_text('["HIDDEN"]')
        self.assert_failed(self.run_script("alerts.py", self.root / "private.json"))

    def test_waits_for_the_final_state(self):
        for states, printed in ((["pending", "error", "complete"], alerts.DONE), (["pending"] * 99, alerts.FAILED),
                                (["error"] * 99, alerts.FAILED)):
            answers = iter(states)

            def gh(path, method="GET", payload=None):
                if path == f"{SARIFS}/s1":
                    if (state := next(answers)) == "error":
                        raise GitHubError("HIDDEN")
                    return {"processing_status": state}
                return self.answers[f"{method} {path}"]["body"]

            (self.root / "private.json").write_text("[]")
            out = io.StringIO()
            with self.subTest(printed), mock.patch.dict(os.environ, self.env), mock.patch.object(alerts, "gh", gh), \
                    mock.patch.object(alerts.time, "sleep") as sleep, contextlib.redirect_stdout(out):
                with self.assertRaises(SystemExit) if printed == alerts.FAILED else contextlib.nullcontext():
                    alerts.main(self.root / "private.json")
            self.assertIn(printed, out.getvalue())
            self.assertNotIn("HIDDEN", out.getvalue())
            self.assertEqual(sleep.call_count, min(len(states) - states.count("complete"), alerts.POLLS))

    def test_a_release_branch_gets_its_own_alerts(self):
        self.set_base("release/v1.2.x")
        self.upload(self.fault)
        self.assertEqual(self.sent()[0]["ref"], "refs/heads/release/v1.2.x")

    def test_a_branch_that_can_have_a_pr_gets_no_alert(self):
        """GitHub shows the alerts of a branch on the open PR from that branch."""
        self.set_base("feat/first-part")
        self.assertEqual(self.upload(self.fault).returncode, 0)
        self.assertEqual(self.sent()[0]["ref"], "refs/heads/main")
        self.set_base("release/v1.2.x")
        self.answers[open_prs("release%2Fv1.2.x")] = {"body": [{"number": 9}]}
        self.assertEqual(self.upload(self.fault).returncode, 0)
        self.assertEqual(self.sent()[0]["ref"], "refs/heads/main")

    def test_uploads_nothing_when_the_default_branch_has_an_open_pr(self):
        self.answers[open_prs("main")] = {"body": [{"number": 9}]}
        for base in ("main", "feat/first-part"):
            for faults in ([], [self.fault]):
                with self.subTest(base=base, faults=len(faults)):
                    self.set_base(base)
                    self.assert_failed(self.upload(*faults), alerts.NO_BRANCH)
                    self.assertNotIn("POST", [method for method, _, _ in self.log("gh")])

    def test_a_pr_from_a_fork_looks_like_any_other(self):
        seen = set()
        for head_repo in ("o/r", "stranger/r"):
            for faults in ([], [self.fault]):
                self.set_base("main", head_repo)
                done = self.upload(*faults)
                self.assertEqual(self.sent()[0]["ref"], "refs/heads/main")
                seen.add((done.returncode, done.stdout, done.stderr))
        self.answers[f"POST {SARIFS}"] = {"error": "HTTP 403: Resource not accessible by integration"}
        self.assert_failed(self.upload(self.fault))
        self.assert_failed(self.upload())
        self.assertEqual(len(seen), 1)

    def test_a_private_repository_uploads_nothing(self):
        self.set_event({"repository": {"private": True}})
        done = self.upload()
        self.assertEqual((done.returncode, self.log("gh")), (0, []))

    def test_an_odd_text_does_not_stop_the_upload(self):
        odd = {"file": "/a dir/x:y?#é\ud800.txt", "line": None, "summary": "A\x00B\x1b\ud800 \"q\"\n::error::x"}
        self.assertEqual(self.upload(self.fault | odd).returncode, 0)
        (result,) = self.sent()[1]["results"]
        self.assertEqual(result["locations"][0]["physicalLocation"],
                         {"artifactLocation": {"uri": "a%20dir/x%3Ay%3F%23%C3%A9.txt"}, "region": {"startLine": 1}})
        self.assertTrue(result["message"]["text"].startswith('AB "q"\n::error::x\n\nHow it fails'))
        self.upload(self.fault | {"file": "/"})
        (result,) = self.sent()[1]["results"]
        self.assertEqual(result["locations"][0]["physicalLocation"]["artifactLocation"], {"uri": "unknown"})


if __name__ == "__main__":
    unittest.main()
