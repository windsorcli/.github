import json
import os
import subprocess
import unittest

from fakes import CALLOUT, ScriptTest, thread, thread_page
from summary import END, START

COMMENTED = "2027-01-01T12:00:00Z"


class PrepareTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "o" / "r.git"
        self.repo.mkdir(parents=True)
        self.workspace = self.root / "review"
        self.git("init", "--quiet", "--initial-branch=main")
        self.write("main.txt", "one\n")
        self.write("CLAUDE.md", "base rules\n")
        self.commit("base")
        self.git("checkout", "--quiet", "-b", "change")
        self.write("main.txt", "one\ntwo\n")
        self.head = self.commit("change")
        self.answer_pr()

    def git(self, *arguments):
        command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments]
        return subprocess.run(command, cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def write(self, name, text):
        (self.repo / name).write_text(text)

    def commit(self, message):
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", message)
        return self.git("rev-parse", "HEAD")

    def answer_pr(self, head_repo="o/r", sha=None, body=None):
        head = {"sha": sha or self.head, "ref": "fix/a&b", "repo": head_repo and {"full_name": head_repo}}
        self.answers["GET repos/o/r/pulls/7"] = {"body": {"body": body, "head": head, "base": {"ref": "main"}}}

    def answer_push(self, timestamp, sha=None, repo="o/r"):
        path = f"GET repos/{repo}/activity?ref=refs%2Fheads%2Ffix%2Fa%26b&per_page=1"
        self.answers[path] = {"body": [{"after": sha or self.head, "timestamp": timestamp}]}

    def prepare(self, *arguments):
        return self.run_script("prepare.py", *arguments, self.workspace)

    def assert_stopped(self, done, text):
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn(text, done.stdout)
        self.assertNotIn("head-sha", self.outputs())
        self.assertFalse(self.workspace.exists())

    def test_writes_the_pr_as_data(self):
        done = self.prepare()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("+two", (self.workspace / "diff.patch").read_text())
        self.assertEqual((self.workspace / "head" / "main.txt").read_text(), "one\ntwo\n")
        self.assertEqual(self.outputs(), {"pr-number": "7", "open-threads": "0", "head-sha": self.head})
        self.assertEqual(list(self.workspace.rglob(".git")), [])

    def test_takes_the_rules_from_the_base_branch(self):
        self.write("CLAUDE.md", "new rules\n")
        self.write("REVIEW.md", "new review rules\n")
        self.answer_pr(sha=self.commit("rules"))
        self.prepare()
        self.assertEqual((self.workspace / "rules" / "CLAUDE.md").read_text(), "base rules\n")
        self.assertFalse((self.workspace / "rules" / "REVIEW.md").exists())

    def test_follows_a_symlink_to_the_rules(self):
        self.git("checkout", "--quiet", "main")
        self.write("AGENTS.md", "agent rules\n")
        os.symlink("AGENTS.md", self.repo / "REVIEW.md")
        self.commit("link")
        self.prepare()
        self.assertEqual((self.workspace / "rules" / "REVIEW.md").read_text(), "agent rules\n")
        self.assertEqual((self.workspace / "rules" / "CLAUDE.md").read_text(), "base rules\n")

    def test_ignores_the_git_attributes_of_the_pr(self):
        self.write(".gitattributes", "main.txt -diff ident\n")
        self.write("main.txt", "one\n$Id$\n")
        self.answer_pr(sha=self.commit("attributes"))
        self.prepare()
        self.assertIn("+$Id$", (self.workspace / "diff.patch").read_text())
        self.assertEqual((self.workspace / "head" / "main.txt").read_text(), "one\n$Id$\n")

    def test_uses_the_git_attributes_of_the_base_branch(self):
        self.git("checkout", "--quiet", "main")
        self.write(".gitattributes", "*.lock -diff\n")
        self.commit("attributes")
        self.write("a.lock", "generated\n")
        self.answer_pr(sha=self.commit("lock"))
        self.git("branch", "--force", "change")
        self.git("reset", "--quiet", "--hard", "HEAD^")
        self.prepare()
        self.assertIn("Binary files /dev/null and b/a.lock differ", (self.workspace / "diff.patch").read_text())

    def test_writes_a_symlink_as_a_plain_file(self):
        os.symlink("/etc/passwd", self.repo / "link")
        self.answer_pr(sha=self.commit("link"))
        self.prepare()
        self.assertFalse((self.workspace / "head" / "link").is_symlink())
        self.assertEqual((self.workspace / "head" / "link").read_text(), "/etc/passwd")

    def test_diffs_against_the_merge_base(self):
        self.git("checkout", "--quiet", "main")
        self.write("other.txt", "later\n")
        self.commit("later")
        self.prepare()
        self.assertNotIn("other.txt", (self.workspace / "diff.patch").read_text())

    def test_refuses_a_fork(self):
        self.answer_pr(head_repo="stranger/r")
        self.assert_stopped(self.prepare(), "is from a fork")

    def test_refuses_a_deleted_fork(self):
        self.env["ALLOW_FORKS"] = "true"
        self.answer_pr(head_repo=None)
        self.assert_stopped(self.prepare(), "is from a fork")

    def test_accepts_a_fork_when_the_caller_allows_it(self):
        self.env |= {"ALLOW_FORKS": "true", "COMMENTED_AT": COMMENTED}
        self.answer_pr(head_repo="stranger/r")
        self.answer_push("2027-01-01T11:59:59Z", repo="stranger/r")
        self.assertEqual(self.prepare().returncode, 0)
        self.assertEqual(self.outputs()["head-sha"], self.head)

    def test_accepts_a_push_before_the_comment(self):
        self.env["COMMENTED_AT"] = COMMENTED
        self.answer_push("2027-01-01T11:59:59Z")
        self.assertEqual(self.prepare().returncode, 0)

    def test_refuses_a_push_after_the_comment(self):
        self.env["COMMENTED_AT"] = COMMENTED
        self.answer_push("2027-01-01T12:00:01Z")
        self.assert_stopped(self.prepare(), "pushed after the /review comment")

    def test_refuses_a_head_with_no_known_push(self):
        self.env["COMMENTED_AT"] = COMMENTED
        self.answer_push("2027-01-01T11:00:00Z", sha="0" * 40)
        self.assert_stopped(self.prepare(), "does not show when")

    def test_refuses_a_pr_number_that_is_not_a_number(self):
        self.env["PR_NUMBER"] = "7/files"
        self.assert_stopped(self.prepare(), "not a number")
        self.assertEqual(self.log("gh"), [])

    def test_lists_the_threads_that_are_open_or_answered(self):
        self.answers["POST threads None"] = thread_page(
            [thread(1), thread(2, resolved=True), thread(3, "github-actions", "person", resolved=True)], "next"
        )
        self.answers["POST threads next"] = thread_page([thread(4, "person"), thread(5, "github-actions-fan"), thread(6)])
        self.prepare()
        threads = json.loads((self.workspace / "threads.json").read_text())
        self.assertEqual([item["id"] for item in threads], ["PRRT_1", "PRRT_3", "PRRT_6"])

    def test_ignores_the_threads_of_other_workflows(self):
        old = "**Title**\n\n_High Severity_ · `main.txt:2`"
        self.answers["POST threads None"] = thread_page([thread(1, body="Lint: too long."), thread(2, body=old)])
        self.prepare()
        threads = json.loads((self.workspace / "threads.json").read_text())
        self.assertEqual([item["id"] for item in threads], ["PRRT_2"])

    def reviewed(self, commit):
        return f"Text.\n\n{START}\n\n{CALLOUT}\n\nReviewed commit {commit}.\n\n{END}\n"

    def test_lists_only_open_threads_for_a_push(self):
        self.answers["POST threads None"] = thread_page([thread(1), thread(2, "github-actions", "person")])
        self.prepare("--push")
        threads = json.loads((self.workspace / "threads.json").read_text())
        self.assertEqual([item["id"] for item in threads], ["PRRT_1"])
        self.assertEqual((self.outputs()["open-threads"], self.outputs()["refresh"]), ("1", "false"))

    def test_a_push_with_no_open_thread_refreshes_the_summary(self):
        self.answer_pr(body=self.reviewed("a" * 40))
        self.assertEqual(self.prepare("--push").returncode, 0)
        expected = {"pr-number": "7", "open-threads": "0", "refresh": "true", "head-sha": self.head}
        self.assertEqual(self.outputs(), expected)
        self.assertIn("+two", (self.workspace / "diff.patch").read_text())

    def test_a_push_with_nothing_to_do_stops_early(self):
        warning = self.reviewed(self.head).replace("[!NOTE]", "[!WARNING]").replace("Reviewed commit", "See")
        for name, body in {
            "no body": None,
            "no block": "Text.",
            "incomplete review": warning,
            "summary of the head": self.reviewed(self.head),
        }.items():
            with self.subTest(name):
                self.answer_pr(body=body)
                self.assertEqual(self.prepare("--push").returncode, 0)
                self.assertEqual(self.outputs(), {"pr-number": "7", "open-threads": "0", "refresh": "false"})
                self.assertFalse(self.workspace.exists())


if __name__ == "__main__":
    unittest.main()
