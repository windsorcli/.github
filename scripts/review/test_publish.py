import json
import re
import unittest

from fakes import CALLOUT, ScriptTest, finding, thread, thread_page
from findings import diff_lines
from github import FINDING
from publish import new_body
from summary import END, NOTICE, START, render
from text import BREAK

PR = "repos/o/r/pulls/7"


class PublishTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env |= {"HEAD_SHA": "c" * 40, "RUN_URL": "https://github.example/run/1"}
        self.answers |= {
            f"GET {PR}": {"body": {"body": "The author's text.", "head": {"sha": "c" * 40}}},
            f"PATCH {PR}": {"body": {}},
            f"POST {PR}/reviews": {"body": {}},
            f"POST {PR}/comments": {"body": {}},
        }

    def publish(self, *findings, **changes):
        result = {"complete": True, "reason": "", "summary": CALLOUT, "findings": list(findings), "hold": False} | changes
        (self.root / "review.json").write_text(json.dumps(result))
        return self.run_script("publish.py", self.root / "review.json")

    def sent(self, method, path):
        return [payload for m, p, payload in self.log("gh") if (m, p) == (method, path)]

    def body(self):
        return self.sent("PATCH", PR)[-1]["body"]

    def comments(self):
        """The comments on lines."""
        return [comment for review in self.sent("POST", f"{PR}/reviews") for comment in review["comments"]]

    def file_comments(self):
        return self.sent("POST", f"{PR}/comments")

    def job_summary(self):
        path = self.root / "job-summary"
        return path.read_text() if path.exists() else ""

    def assert_only_the_summary(self, summary=CALLOUT):
        self.assertEqual(self.body(), f"The author's text.\n\n{render(summary, 'c' * 40, 'c' * 40)}\n")

    def test_posts_a_clean_review(self):
        self.assertEqual(self.publish().returncode, 0)
        state = f"<!-- claude-code-review:state reviewed={'c' * 40} summarized={'c' * 40} -->"
        self.assertEqual(self.body(), f"The author's text.\n\n{START}\n\n{CALLOUT}\n\n{state}\n\n{END}\n")
        self.assertEqual((self.comments(), self.file_comments(), self.job_summary()), ([], [], ""))

    def test_posts_each_important_finding_and_three_nits(self):
        important = [finding(summary=f"Fault {n}.", in_diff=True) for n in range(5)]
        nits = [finding(summary=f"Nit {n}.", severity="nit", in_diff=True) for n in range(5)]
        done = self.publish(*nits, *important)
        bodies = [comment["body"] for comment in self.comments()]
        self.assertEqual(sum(body.startswith("**Important:** Fault") for body in bodies), 5)
        self.assertEqual([body.split("\n")[0] for body in bodies if "**Nit:**" in body],
                         ["**Nit:** Nit 0.", "**Nit:** Nit 1.", "**Nit:** Nit 2."])
        self.assertEqual(done.returncode, 0)
        self.assertIn("**Nits over the limit of 3**\n\n- `main.txt:2`: Nit 3. **How", self.job_summary())
        self.assertNotIn("Nit 2.", self.job_summary())
        self.assert_only_the_summary()
        self.assertEqual(self.sent("POST", f"{PR}/reviews")[0]["commit_id"], "c" * 40)

    def test_an_older_bug_is_only_in_the_job_summary(self):
        """That is also so when the repository has no issue job, or when that job fails later."""
        for private in (False, True):
            with self.subTest(private=private):
                self.set_event({"repository": {"private": private}})
                (self.root / "job-summary").unlink(missing_ok=True)
                self.assertEqual(self.publish(finding(severity="pre_existing", in_diff=True)).returncode, 0)
                self.assertEqual((self.comments(), self.file_comments()), ([], []))
                self.assert_only_the_summary()
                self.assertEqual(
                    self.job_summary(),
                    "**Faults that were there before this PR**\n\n- `main.txt:2`: The new line is wrong. "
                    "**How it fails:** Read line 2. It gives the wrong text.\n\n",
                )

    def test_a_private_repository_has_an_older_security_fault_only_in_the_job_summary(self):
        self.set_event({"repository": {"private": True}})
        self.publish(finding(severity="pre_existing", security=True))
        self.assert_only_the_summary()
        self.assertEqual((self.comments(), self.file_comments()), ([], []))
        self.assertIn("The new line is wrong.", self.job_summary())

    def test_a_finding_on_another_line_is_a_comment_on_the_file(self):
        self.assertEqual(self.publish(finding(line=40, changed_file="main.txt")).returncode, 0)
        self.assertEqual(self.comments(), [])
        self.assertEqual(self.file_comments(), [{
            "commit_id": "c" * 40,
            "path": "main.txt",
            "subject_type": "file",
            "body": "**Important:** `main.txt:40`: The new line is wrong."
            f"\n\n**How it fails:** Read line 2. It gives the wrong text.\n\n{FINDING}",
        }])
        self.assert_only_the_summary()
        self.assertEqual(self.job_summary(), "")

    def test_a_finding_in_another_file_is_a_comment_on_the_changed_file(self):
        self.publish(finding(file="other.txt", line=None, changed_file="main.txt", severity="nit"))
        (comment,) = self.file_comments()
        self.assertEqual(comment["path"], "main.txt")
        self.assertTrue(comment["body"].startswith("**Nit:** `other.txt`: The new line is wrong."))

    def test_a_finding_with_no_changed_file_fails_the_job(self):
        self.assertEqual(self.publish(finding(line=40)).returncode, 1)
        self.assertEqual(self.file_comments(), [])
        self.assertIn("**Findings that are not posted**\n\n- `main.txt:40`", self.job_summary())

    def test_a_rejected_comment_does_not_stop_the_others(self):
        found = [finding(in_diff=True), finding(line=40, changed_file="main.txt", summary="Elsewhere.")]
        for path, lost, kept in (("reviews", "The new line is wrong.", "Elsewhere."),
                                 ("comments", "Elsewhere.", "The new line is wrong.")):
            with self.subTest(path):
                (self.root / "job-summary").unlink(missing_ok=True)
                saved, self.answers[f"POST {PR}/{path}"] = self.answers[f"POST {PR}/{path}"], {"error": "HTTP 422"}
                done = self.publish(*found)
                self.assertEqual(done.returncode, 1)
                self.assertIn("HTTP 422", done.stdout)
                self.assertIn(lost, self.job_summary())
                self.assertNotIn(kept, self.job_summary())
                self.assert_only_the_summary()
                self.answers[f"POST {PR}/{path}"] = saved
        self.assertEqual((len(self.comments()), len(self.file_comments())), (2, 2))

    def test_the_text_of_a_finding_is_not_active(self):
        """A PR from a fork can choose the text that the model repeats."""
        text = "Ask @org/team, see [this](https://x.test) <img src=x> and #12."
        found = [finding(in_diff=True), finding(line=40, changed_file="main.txt"), finding(severity="pre_existing")]
        self.publish(*[item | {"summary": text, "failure_scenario": text, "file": "a\n<!-- x"} for item in found])
        texts = [self.comments()[0]["body"], self.file_comments()[0]["body"], self.job_summary()]
        for written in texts:
            for active in ("@org", "](http", "https://", "<img", "#12"):
                self.assertNotIn(active, written)
            self.assertEqual(written.count(f"@{BREAK}org/team"), 2)
            self.assertEqual(written.replace(FINDING, "").count("<!--"), 0)
        self.assertIn(f"`a <!{BREAK}-- x:40`", texts[1])
        self.assert_only_the_summary()

    def test_a_backtick_of_one_part_does_not_open_the_next(self):
        text = {"summary": "The ` is `<b>`.", "failure_scenario": "Run `<img src=x>`."}
        long = finding(file="x" * 4000, line=40, changed_file="main.txt", summary="See `@person`.")
        self.publish(finding(severity="pre_existing", **text), finding(in_diff=True, **text), long)
        for written in (self.job_summary(), self.comments()[0]["body"], self.file_comments()[0]["body"]):
            for line in written.replace(FINDING, "").split("\n"):
                outside = "".join(re.split("(`[^`]+`)", line)[::2])
                self.assertNotRegex(outside, r"<\w|@\w")

    def test_a_pr_from_a_fork_gets_the_same_comments_and_body(self):
        found = [finding(in_diff=True), finding(line=40, changed_file="main.txt"), finding(severity="pre_existing")]
        writes = []
        for repo in ("o/r", "stranger/r"):
            self.answers[f"GET {PR}"]["body"]["head"] = {"sha": "c" * 40, "ref": "x", "repo": {"full_name": repo}}
            (self.root / "gh.log").unlink(missing_ok=True)
            self.assertEqual(self.publish(*found).returncode, 0)
            writes.append([call for call in self.log("gh") if call[0] != "GET"])
        self.assertEqual(writes[0], writes[1])

    def test_names_the_shared_files_that_the_review_did_not_see(self):
        self.publish(missing="It cannot see `v4`.\nIt cannot see `v5`.")
        self.assert_only_the_summary()
        self.assertIn("did not see**\n\n- It cannot see `v4`.\n- It cannot see `v5`.\n", self.job_summary())

    def test_no_body_has_a_notice_or_a_note(self):
        """The body of a public repository is the same with and without an older security fault."""
        for name, findings, changes in (
            ("clean", [], {}),
            ("an older bug", [finding(severity="pre_existing")], {}),
            ("not complete", [], {"complete": False, "reason": "It failed."}),
            ("held", [finding()], {"complete": False, "reason": "It failed.", "hold": True}),
        ):
            with self.subTest(name):
                self.publish(*findings, **changes)
                self.assertNotIn(NOTICE, self.body() + self.job_summary())
                self.assertEqual(self.body().split(START)[1].count("\n\n"), 3 if not changes else 2)

    def test_a_security_fault_that_the_pr_adds_is_a_comment(self):
        self.publish(finding(in_diff=True, security=True))
        self.assertTrue(self.comments()[0]["body"].startswith("**Important:** The new line is wrong."))

    def test_does_not_post_its_own_comments_twice(self):
        found = [finding(in_diff=True), finding(line=40, changed_file="main.txt")]
        self.publish(*found)
        posted = [self.comments()[0], self.file_comments()[0]]
        self.answers["POST threads None"] = thread_page(
            [thread(n, body=comment["body"], line=comment.get("line")) for n, comment in enumerate(posted)]
        )
        self.assertEqual(self.publish(*found).returncode, 0)
        self.assertEqual((len(self.comments()), len(self.file_comments())), (1, 1))

    def test_replaces_the_old_summary(self):
        old = f"Text.\r\n\r\n{START}\nThe last one.\n{END}\n"
        self.answers[f"GET {PR}"]["body"]["body"] = old
        self.publish()
        self.assertEqual(self.body().count(START), 1)
        self.assertNotIn("The last one.", self.body())

    def test_keeps_the_text_after_the_old_summary(self):
        self.assertEqual(new_body(f"A\n\n{START}\nold\n{END}\n\nB", "NEW"), "A\n\nB\n\nNEW")
        self.assertEqual(new_body(None, "NEW"), "NEW")

    def test_a_marker_in_the_output_does_not_end_the_block(self):
        self.publish(summary=f"{CALLOUT} {END}", findings=[])
        self.assertEqual((self.body().count(START), self.body().count(END)), (1, 1))

    def test_posts_a_stub_when_the_review_did_not_complete(self):
        done = self.publish(complete=False, reason="The review call failed.", summary="")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.body(), (
            f"The author's text.\n\n{START}\n\n> [!WARNING]\n> The review did not complete. See the "
            f"[run]({self.env['RUN_URL']}), then comment `/review` to start it again.\n\n{END}\n"
        ))
        self.assertIn("The review call failed.", self.job_summary())

    def test_posts_a_stub_when_the_result_is_missing_or_malformed(self):
        for text in (None, "{", "[]", '{"complete": true}', json.dumps({"complete": True, "findings": [1]})):
            with self.subTest(text=text):
                path = self.root / "result.json"
                path.unlink(missing_ok=True)
                if text is not None:
                    path.write_text(text)
                self.assertEqual(self.run_script("publish.py", path).returncode, 1)
                self.assertIn("The review did not complete.", self.body())
        self.assertEqual(self.comments(), [])

    def test_writes_rejected_comments_to_the_job_summary(self):
        self.answers[f"POST {PR}/reviews"] = {"error": "HTTP 422"}
        done = self.publish(finding(in_diff=True), finding(in_diff=True, severity="nit"))
        self.assertEqual(done.returncode, 1)
        self.assertIn("HTTP 422", done.stdout)
        self.assertEqual((self.root / "job-summary").read_text().count("**How it fails:** Read line 2."), 2)

    def test_keeps_the_findings_when_it_cannot_read_the_threads(self):
        self.answers["POST threads None"] = {"error": "HTTP 502"}
        done = self.publish(finding(in_diff=True))
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.comments(), [])
        self.assertIn("The new line is wrong.", (self.root / "job-summary").read_text())

    def test_holds_findings_that_can_be_repeats(self):
        found = [finding(in_diff=True), finding(severity="pre_existing")]
        done = self.publish(*found, hold=True, complete=False, reason="The check failed.")
        self.assertEqual(done.returncode, 1)
        self.assertEqual((self.comments(), self.file_comments()), ([], []))
        self.assertNotIn("The new line is wrong.", self.body())
        self.assertEqual((self.root / "job-summary").read_text().count("The new line is wrong."), 2)

    def test_does_not_replace_the_body_when_it_cannot_read_it(self):
        self.answers[f"GET {PR}"] = {"error": "HTTP 502"}
        self.assertEqual(self.publish(finding(in_diff=True)).returncode, 1)
        self.assertEqual(self.sent("PATCH", PR), [])
        self.assertIn("The new line is wrong.", (self.root / "job-summary").read_text())

    def test_posts_the_comments_when_github_rejects_the_body(self):
        self.answers[f"PATCH {PR}"] = {"error": "HTTP 422"}
        done = self.publish(finding(in_diff=True), finding(line=40, changed_file="main.txt"))
        self.assertEqual(done.returncode, 1)
        self.assertEqual((len(self.comments()), len(self.file_comments())), (1, 1))


class ResolveTest(ScriptTest):
    def resolve(self, *ids):
        (self.root / "ids.json").write_text(json.dumps(ids))
        return self.run_script("resolve.py", self.root / "ids.json")

    def resolved(self):
        return [p["variables"]["id"] for _, _, p in self.log("gh") if p and p["query"].startswith("mutation")]

    def test_resolves_only_open_bot_threads_with_no_answer(self):
        self.answers["POST resolve"] = {"body": {"data": {}}}
        self.answers["POST threads None"] = thread_page(
            [thread(1), thread(2, "github-actions", "person"), thread(3, resolved=True), thread(4, "person")]
        )
        done = self.resolve("PRRT_1", "PRRT_2", "PRRT_3", "PRRT_4", "PRRT_other")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.resolved(), ["PRRT_1"])

    def test_fails_when_github_refuses(self):
        self.answers["POST resolve"] = {"body": {"errors": [{"message": "no permission"}]}}
        self.answers["POST threads None"] = thread_page([thread(1)])
        done = self.resolve("PRRT_1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("no permission", done.stderr)


class DiffLinesTest(unittest.TestCase):
    def test_counts_the_lines_of_each_hunk(self):
        patch = "\n".join([
            "diff --git a/a b/a", "--- a/a", "+++ b/a", "@@ -1,3 +1,3 @@", " 1", "-2", "+++ b/fake", " 3",
            "@@ -10 +10,0 @@", "-gone", "\\ No newline at end of file",
            "diff --git a/b c b/b c", "--- a/b c\t", "+++ b/b c\t", "@@ -0,0 +1,2 @@", "+x", "+y",
            "diff --git a/d b/d", "--- a/d", "+++ /dev/null", "@@ -1 +0,0 @@", "-z", "",
        ])
        self.assertEqual(diff_lines(patch), {"a": {1, 2, 3}, "b c": {1, 2}, "d": set()})

    def test_names_a_file_with_no_hunk(self):
        patch = "\n".join([
            "diff --git a/old b/new", "similarity index 100%", "rename from old", "rename to new",
            "diff --git a/run b/run", "old mode 100644", "new mode 100755",
            "diff --git a/p.png b/p.png", "Binary files a/p.png and b/p.png differ",
            "diff --git a/q \"b/q\\t\"", "rename from q", "rename to \"q\\t\"", "",
        ])
        self.assertEqual(diff_lines(patch), {"new": set(), "run": set(), "p.png": set()})


if __name__ == "__main__":
    unittest.main()
