import json
import unittest

from fakes import CALLOUT, ScriptTest, finding, thread, thread_page
from findings import diff_lines
from publish import MAX_BODY, new_body
from summary import END, NOTICE, START

PR = "repos/o/r/pulls/7"


class PublishTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env |= {"HEAD_SHA": "c" * 40, "RUN_URL": "https://github.example/run/1"}
        self.answers |= {
            f"GET {PR}": {"body": {"body": "The author's text.", "head": {"sha": "c" * 40}}},
            f"PATCH {PR}": {"body": {}},
            f"POST {PR}/reviews": {"body": {}},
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
        return [comment for review in self.sent("POST", f"{PR}/reviews") for comment in review["comments"]]

    def test_posts_a_clean_review(self):
        self.assertEqual(self.publish().returncode, 0)
        self.assertTrue(self.body().startswith(f"The author's text.\n\n{START}\n\n{CALLOUT}"))
        self.assertIn(f"Reviewed commit {'c' * 40}.", self.body())
        self.assertEqual(self.comments(), [])

    def test_posts_each_important_finding_and_three_nits(self):
        important = [finding(summary=f"Fault {n}.", in_diff=True) for n in range(5)]
        nits = [finding(summary=f"Nit {n}.", severity="nit", in_diff=True) for n in range(5)]
        done = self.publish(*nits, *important)
        bodies = [comment["body"] for comment in self.comments()]
        self.assertEqual(sum(body.startswith("**Important:** Fault") for body in bodies), 5)
        self.assertEqual([body.split("\n")[0] for body in bodies if "**Nit:**" in body],
                         ["**Nit:** Nit 0.", "**Nit:** Nit 1.", "**Nit:** Nit 2."])
        self.assertIn("Left out 2 nits", done.stdout)
        self.assertEqual(self.sent("POST", f"{PR}/reviews")[0]["commit_id"], "c" * 40)

    def test_a_pre_existing_fault_is_only_in_the_summary(self):
        self.publish(finding(severity="pre_existing", in_diff=True))
        self.assertEqual(self.comments(), [])
        self.assertIn("**Faults that were there before this PR**\n\n- `main.txt:2`: The new line is wrong.", self.body())

    def test_a_finding_outside_the_diff_is_in_the_summary(self):
        self.publish(finding(line=40))
        self.assertEqual(self.comments(), [])
        self.assertIn("- `main.txt:40`: The new line is wrong. **How it fails:** Read line 2.", self.body())

    def test_names_the_shared_files_that_the_review_did_not_see(self):
        self.publish(finding(line=40), missing="It cannot see `v4`.\nIt cannot see `v5`.")
        self.assertIn("The new line is wrong.", self.body())
        self.assertIn("\n\nIt cannot see `v4`.\n\nIt cannot see `v5`.\n", self.body())

    def test_each_body_of_a_public_repository_has_the_notice(self):
        for name, findings, changes in (
            ("clean", [], {}),
            ("an older fault", [finding(severity="pre_existing")], {}),
            ("not complete", [], {"complete": False, "reason": "It failed."}),
            ("held", [finding()], {"complete": False, "reason": "It failed.", "hold": True}),
            ("too long", [finding(severity="pre_existing", summary="x" * 9000)] * 8, {}),
        ):
            with self.subTest(name):
                self.publish(*findings, **changes)
                self.assertEqual(self.body().count(f"\n\n{NOTICE}\n\n"), 1)
        self.run_script("publish.py", self.root / "none.json")
        self.assertIn(NOTICE, self.body())

    def test_a_private_repository_gets_no_notice(self):
        self.set_event({"repository": {"private": True}})
        for complete in (True, False):
            self.publish(finding(severity="pre_existing", security=True), complete=complete)
            self.assertIn("The new line is wrong.", self.body())
            self.assertNotIn(NOTICE, self.body())

    def test_a_security_fault_that_the_pr_adds_is_a_comment(self):
        self.publish(finding(in_diff=True, security=True))
        self.assertTrue(self.comments()[0]["body"].startswith("**Important:** The new line is wrong."))

    def test_does_not_post_its_own_comment_twice(self):
        self.publish(finding(in_diff=True))
        posted = self.comments()[0]
        self.answers["POST threads None"] = thread_page([thread(1, body=posted["body"])])
        self.assertEqual(self.publish(finding(in_diff=True)).returncode, 0)
        self.assertEqual(len(self.comments()), 1)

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
        self.publish(summary=f"{CALLOUT} {END}", findings=[finding(line=40, summary=f"See {START}.")])
        self.assertEqual((self.body().count(START), self.body().count(END)), (1, 1))

    def test_posts_a_stub_when_the_review_did_not_complete(self):
        done = self.publish(complete=False, reason="The review call failed.", summary="")
        self.assertEqual(done.returncode, 1)
        self.assertIn("> **Review did not complete**\n>\n> The review call failed.", self.body())
        self.assertIn(self.env["RUN_URL"], self.body())

    def test_posts_a_stub_when_the_result_is_missing_or_malformed(self):
        for text in (None, "{", "[]", '{"complete": true}', json.dumps({"complete": True, "findings": [1]})):
            with self.subTest(text=text):
                path = self.root / "result.json"
                path.unlink(missing_ok=True)
                if text is not None:
                    path.write_text(text)
                self.assertEqual(self.run_script("publish.py", path).returncode, 1)
                self.assertIn("Review did not complete", self.body())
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
        self.assertEqual(self.comments(), [])
        self.assertNotIn("The new line is wrong.", self.body())
        self.assertIn("has 2 findings that are not posted here", self.body())
        self.assertEqual((self.root / "job-summary").read_text().count("The new line is wrong."), 2)

    def test_names_newer_commits(self):
        self.publish()
        self.assertNotIn("newer commits", self.body())
        self.answers[f"GET {PR}"]["body"]["head"]["sha"] = "d" * 40
        self.publish()
        self.assertIn("The PR has newer commits. Comment `/review` to review them.", self.body())

    def test_does_not_replace_the_body_when_it_cannot_read_it(self):
        self.answers[f"GET {PR}"] = {"error": "HTTP 502"}
        self.assertEqual(self.publish(finding(in_diff=True)).returncode, 1)
        self.assertEqual(self.sent("PATCH", PR), [])
        self.assertIn("The new line is wrong.", (self.root / "job-summary").read_text())

    def test_moves_long_lists_to_the_job_summary(self):
        self.publish(*[finding(severity="pre_existing", summary="x" * 9000) for _ in range(8)])
        self.assertLess(len(self.body()), MAX_BODY)
        self.assertLess(MAX_BODY, 65536 - 5000)
        self.assertIn(CALLOUT, self.body())
        self.assertIn("has 8 more findings that did not fit here", self.body())
        self.assertIn("x" * 9000, (self.root / "job-summary").read_text())

    def test_a_long_description_gets_no_note_about_findings(self):
        self.answers[f"GET {PR}"]["body"]["body"] = "x" * MAX_BODY
        self.publish()
        self.assertNotIn("did not fit here", self.body())

    def test_posts_the_comments_when_github_rejects_the_body(self):
        self.answers[f"PATCH {PR}"] = {"error": "HTTP 422"}
        done = self.publish(finding(in_diff=True), finding(line=40, summary="Elsewhere."))
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(self.comments()), 1)
        self.assertIn("Elsewhere.", (self.root / "job-summary").read_text())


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
        self.assertEqual(diff_lines(patch), {"a": {1, 2, 3}, "b c": {1, 2}})


if __name__ == "__main__":
    unittest.main()
