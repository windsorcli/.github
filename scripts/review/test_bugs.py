import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fakes import ScriptTest, block, finding, issue, issue_page, reply
from test_model import ModelScriptTest

DESCRIBE, KNOWN = "Describe the real bugs", "Find the bugs that the repository"


def days_ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def older(**changes):
    return finding(**{"severity": "pre_existing", "security": False} | changes)


class PrepareTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.pr = {
            "head": {"repo": {"full_name": "o/r"}},
            "base": {"ref": "main", "repo": {"default_branch": "main"}},
        }
        self.answers |= {
            "GET repos/o/r/pulls/7": {"body": self.pr},
            "GET repos/o/r/contents/main.txt?ref=main": {"body": {"type": "file"}},
            "POST issues OPEN None": issue_page([issue(1)]),
            "POST issues CLOSED None": issue_page([]),
        }

    def prepare(self, *findings, **changes):
        result = {"complete": True, "reason": "", "summary": "", "findings": list(findings), "hold": False} | changes
        (self.root / "review.json").write_text(json.dumps(result))
        return self.run_script("bugs.py", "prepare", self.root / "review.json", self.root / "work")

    def read(self, name):
        return json.loads((self.root / "work" / name).read_text())

    def assert_nothing(self, done):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.outputs(), {})
        self.assertFalse((self.root / "work").exists())

    def test_keeps_an_ordinary_older_fault(self):
        done = self.prepare(older(), finding(line=3), finding(line=4, severity="nit"))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.outputs(), {"found": "true"})
        self.assertEqual([row["line"] for row in self.read("bugs/findings.json")], [2])

    def test_a_security_fault_or_an_unknown_mark_gets_no_issue(self):
        unmarked = older()
        del unmarked["security"]
        outputs = set()
        for found in ([], [older(security=True)], [older(security=None)], [older(security="false")], [unmarked]):
            with self.subTest(found=found):
                done = self.prepare(*found)
                self.assert_nothing(done)
                self.assertEqual(self.log("gh"), [])
                outputs.add((done.stdout, done.stderr))
        self.assertEqual(len(outputs), 1)

    def test_a_security_fault_beside_an_ordinary_one_is_nowhere(self):
        done = self.prepare(older(security=True, line=9, summary="Hidden."), older())
        written = "".join(path.read_text() for path in (self.root / "work").rglob("*.*"))
        self.assertNotIn("Hidden.", written + done.stdout + done.stderr)

    def test_a_fault_without_a_place_or_a_scenario_gets_no_issue(self):
        self.assert_nothing(self.prepare(older(line=None), older(failure_scenario=" ")))

    def test_a_review_that_is_not_complete_files_nothing(self):
        self.assert_nothing(self.prepare(older(), complete=False))
        self.assert_nothing(self.prepare(older(), hold=True))

    def test_fails_on_a_malformed_result(self):
        for found in ([1], [older(severity="other")]):
            with self.subTest(found=found):
                done = self.prepare(*found)
                self.assertEqual((done.returncode, self.outputs()), (1, {}))
                self.assertIn("The result of the review is not valid.", done.stdout)
                self.assertNotIn("Traceback", done.stderr)

    def test_one_bug_for_each_line(self):
        self.prepare(older(), older(summary="Again."))
        self.assertEqual(len(self.read("bugs/findings.json")), 1)

    def test_a_fork_and_another_base_file_nothing(self):
        for path, value in (("head", {"repo": {"full_name": "stranger/r"}}), ("head", {"repo": None}),
                            ("base", {"ref": "feat/x", "repo": {"default_branch": "main"}})):
            with self.subTest(value=value):
                self.answers["GET repos/o/r/pulls/7"] = {"body": self.pr | {path: value}}
                self.assert_nothing(self.prepare(older()))

    def test_looks_for_the_file_on_the_release_branch(self):
        self.pr["base"]["ref"] = "release/v1.0.x"
        self.answers["GET repos/o/r/contents/main.txt?ref=release%2Fv1.0.x"] = {"body": {"type": "file"}}
        self.assertEqual(self.prepare(older()).returncode, 0)
        self.assertEqual(self.outputs(), {"found": "true"})

    def test_a_file_that_the_branch_does_not_have(self):
        self.answers["GET repos/o/r/contents/main.txt?ref=main"] = {"error": "gh: Not Found (HTTP 404)"}
        self.answers["GET repos/o/r/contents/docs?ref=main"] = {"body": [{"type": "file"}]}
        self.assert_nothing(self.prepare(older(), older(file="docs"), older(file="../x"), older(file="/x")))

    def test_fails_when_github_does_not_answer(self):
        for path in ("GET repos/o/r/pulls/7", "GET repos/o/r/contents/main.txt?ref=main", "POST issues OPEN None"):
            with self.subTest(path):
                saved, self.answers[path] = self.answers[path], {"error": "HTTP 502"}
                done = self.prepare(older())
                self.assertEqual((done.returncode, self.outputs()), (1, {}))
                self.assertIn("The job summary of the review has the faults", done.stdout)
                self.answers[path] = saved

    def test_reads_all_open_issues_and_the_ones_closed_recently(self):
        self.answers |= {
            "POST issues OPEN None": issue_page([issue(1)], "next"),
            "POST issues OPEN next": issue_page([issue(2, body="x" * 9000)]),
            "POST issues CLOSED None": issue_page([
                issue(3, state="CLOSED", reason="COMPLETED", closed=days_ago(5)),
                issue(4, state="CLOSED", reason="COMPLETED", closed=days_ago(200)),
                issue(5, state="CLOSED", reason="DUPLICATE", closed=days_ago(5)),
            ]),
        }
        self.prepare(older())
        self.assertEqual([row["number"] for row in self.read("known/issues.json")], [1, 2, 3])
        self.assertLess(len((self.root / "work/known/issues/2.md").read_text()), 6100)

    def test_fails_when_it_cannot_read_all_issues(self):
        self.answers |= {f"POST issues OPEN {cursor}": issue_page([issue(1)], "x") for cursor in (None, "x")}
        done = self.prepare(older())
        self.assertEqual(done.returncode, 1)
        self.assertIn("more than 500 issues", done.stdout)


class CompareTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env |= {"ANTHROPIC_API_KEY": "test-key", "CHECK_MODEL": "small", "EFFORT": "low", "MAX_TURNS": "9",
                     "CHECK_BUDGET_USD": "1"}
        (self.root / "work/bugs").mkdir(parents=True)
        (self.root / "work/known/issues").mkdir(parents=True)
        rows = [{"number": n, **older(line=n, summary=f"Fault {n}.")} for n in (1, 2)]
        (self.root / "work/bugs/findings.json").write_text(json.dumps(rows))
        self.known(41, 42)
        self.replies = {DESCRIBE: self.described(1, 2), KNOWN: reply(block([{"bug": 2, "issue": 42}]))}

    def known(self, *numbers):
        rows = [{"number": n, "title": "A bug", "state": "OPEN"} for n in numbers]
        (self.root / "work/known/issues.json").write_text(json.dumps(rows))

    def described(self, *numbers, **changes):
        text = {"title": "It stops", "trigger": "Run it.", "result": "It stops."} | changes
        return reply(block([{"number": n} | text for n in numbers]))

    def compare(self):
        return self.run_script("bugs.py", "compare", self.root / "work", self.root / "bugs.json")

    def bugs(self):
        return json.loads((self.root / "bugs.json").read_text())["bugs"]

    def assert_failed(self, text):
        done = self.compare()
        self.assertEqual((done.returncode, self.outputs()), (1, {}))
        self.assertIn(text, done.stdout)
        self.assertFalse((self.root / "bugs.json").exists())

    def test_links_the_bug_that_has_an_issue(self):
        self.assertEqual(self.compare().returncode, 0)
        self.assertEqual([(bug["line"], bug["summary"], bug["issue"]) for bug in self.bugs()],
                         [(1, "Fault 1.", None), (2, "Fault 2.", 42)])
        self.assertEqual(self.outputs(), {"found": "true"})

    def test_says_when_the_issue_is_closed(self):
        rows = [{"number": 41, "title": "A bug", "state": "OPEN"}, {"number": 42, "title": "A bug", "state": "CLOSED"}]
        (self.root / "work/known/issues.json").write_text(json.dumps(rows))
        self.replies[KNOWN] = reply(block([{"bug": 1, "issue": 41}, {"bug": 2, "issue": 42}]))
        self.compare()
        self.assertEqual([(bug["issue"], bug["closed"]) for bug in self.bugs()], [(41, False), (42, True)])

    def test_the_call_that_describes_the_bugs_does_not_see_the_issues(self):
        self.compare()
        self.assertEqual([call["cwd"] for call in self.log("claude")],
                         [str(self.root / "work/bugs"), str(self.root / "work/known")])

    def test_leaves_out_a_nit(self):
        self.replies |= {DESCRIBE: self.described(2), KNOWN: reply(block([]))}
        self.compare()
        self.assertEqual([bug["line"] for bug in self.bugs()], [2])

    def test_no_bug_is_left(self):
        self.replies[DESCRIBE] = self.described()
        self.assertEqual(self.compare().returncode, 0)
        self.assertEqual((len(self.log("claude")), self.outputs()), (1, {}))

    def test_a_repository_without_issues_needs_no_second_call(self):
        self.known()
        self.assertEqual(self.compare().returncode, 0)
        self.assertEqual(len(self.log("claude")), 1)

    def test_accepts_only_the_numbers_that_it_gave(self):
        for match in ({"bug": 1, "issue": 99}, {"bug": 3, "issue": 42}, {"bug": 0, "issue": 42}):
            with self.subTest(match=match):
                self.replies[KNOWN] = reply(block([match]))
                self.assert_failed("gave numbers that do not exist")
        self.replies[DESCRIBE] = self.described(3)
        self.assert_failed("gave numbers that do not exist")

    def test_text_of_the_call_that_reads_the_issues_goes_nowhere(self):
        self.replies[KNOWN] = reply("::error::Injected\n" + block([{"bug": 1, "issue": 41, "title": "Injected"}]))
        done = self.compare()
        self.assertNotIn("Injected", done.stdout + done.stderr + (self.root / "bugs.json").read_text())

    def test_fails_on_a_reply_in_another_form(self):
        for text in ("No list.", block({}), block([1]), block([{"bug": "1", "issue": 41}]), block([{"bug": True, "issue": 41}])):
            with self.subTest(text=text):
                self.replies[KNOWN] = reply(text)
                self.assert_failed("The known call gave")
        self.replies[DESCRIBE] = self.described(1, title=" ")
        self.assert_failed("no valid title")

    def test_fails_when_a_call_fails_or_has_no_key(self):
        self.replies[KNOWN] = reply("", subtype="error_max_turns", is_error=True)
        self.assert_failed("The known call failed")
        self.env["ANTHROPIC_API_KEY"] = ""
        self.assert_failed("The secret ANTHROPIC_API_KEY is empty")

    def test_discards_a_credential(self):
        self.replies[DESCRIBE] = self.described(1, result="It prints test-key.")
        self.replies[KNOWN] = reply(block([]))
        self.assert_failed("had a credential pattern")


class SecurityMarkTest(ModelScriptTest):
    """The result of model.py goes to bugs.py, as in the two workflows."""

    def setUp(self):
        super().setUp()
        self.answers |= {
            "GET repos/o/r/pulls/7": {"body": {
                "head": {"repo": {"full_name": "o/r"}},
                "base": {"ref": "main", "repo": {"default_branch": "main"}},
            }},
            "GET repos/o/r/contents/main.txt?ref=main": {"body": {"type": "file"}},
            "POST issues OPEN None": issue_page([issue(1)]),
            "POST issues CLOSED None": issue_page([]),
        }

    def steps(self, *findings, missed=()):
        """Returns everything that the two scripts print or write, and the lines of the bugs that can get an issue."""
        for name in ("output", "gh.log", "result.json"):
            (self.root / name).unlink(missing_ok=True)
        self.replies["/code-review"] = reply(block(list(findings)))
        self.replies["Find the older faults"] = reply(block(list(missed)))
        review, _ = self.run_model()
        self.assertEqual(review.returncode, 0, review.stdout + review.stderr)
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory) / "work"
            done = self.run_script("bugs.py", "prepare", self.root / "result.json", work)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            files = {str(path.relative_to(work)): path.read_text() for path in sorted(work.rglob("*.*"))}
        printed = (review.stdout, review.stderr, done.stdout, done.stderr)
        rows = json.loads(files.get("bugs/findings.json", "[]"))
        calls = [(method, path) for method, path, _ in self.log("gh")]
        return (printed, files, self.outputs(), calls), [row["line"] for row in rows]

    def test_only_an_ordinary_older_bug_goes_on(self):
        ordinary = older(line=1)
        marked = older(line=2, security=True)
        by_category = older(line=2, category="security")
        unclear = [older(line=2, security=value) for value in (None, "false", 0)]
        unmarked = older(line=2)
        del unmarked["security"]
        alone, lines = self.steps(ordinary)
        self.assertEqual(lines, [1])
        for hidden in (marked, by_category, *unclear, unmarked):
            with self.subTest(hidden=hidden):
                self.assertEqual(self.steps(hidden, ordinary), (alone, [1]))
        with self.subTest("The security check finds it"):
            self.assertEqual(self.steps(ordinary, older(line=2), missed=[2]), (alone, [1]))

    def test_a_dropped_fault_looks_like_no_fault(self):
        nothing = self.steps()
        self.assertEqual(nothing[1], [])
        self.assertEqual(self.steps(older(security=True)), nothing)
        self.assertEqual(self.steps(older(), missed=[1]), nothing)


if __name__ == "__main__":
    unittest.main()
