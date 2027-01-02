"""Checks the summary block: how a push refreshes it, and how a late review keeps a newer summary."""

import json
import unittest

from fakes import CALLOUT, ScriptTest, finding
from summary import END, NEWER, NOTICE, START, read

PR = "repos/o/r/pulls/7"
PUSHES = "GET repos/o/r/activity?ref=refs%2Fheads%2Ffix%2Fa&per_page=100"
OLD, MIDDLE, NEW = "a" * 40, "b" * 40, "c" * 40
LISTS = (
    "**Findings on lines outside the diff**\n\n- `main.txt:40`: A fault.\n\n"
    "**Faults that were there before this PR**\n\n- `main.txt:2`: An old fault."
)
WARNING = (
    f"{START}\n\n> [!WARNING]\n>\n> **Review did not complete**\n>\n> The review call failed.\n\n{LISTS}\n\n"
    f"See the [run](https://github.example/run/1). Comment `/review` to start it again.\n\n{END}"
)


def callout(name):
    return CALLOUT.replace("It adds a line.", f"The {name} summary.")


def block(reviewed=OLD, findings=LISTS, name="old", notice=NOTICE):
    """A block of a completed review. The blocks of v2.5.0 and older have no notice."""
    parts = (START, callout(name), findings, notice, f"Reviewed commit {reviewed}.", END)
    return "\n\n".join(part for part in parts if part)


class SummaryTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env["RUN_URL"] = "https://github.example/run/1"
        self.answers |= {f"PATCH {PR}": {"body": {}}, f"POST {PR}/reviews": {"body": {}}}
        self.pushed(NEW, MIDDLE, OLD)
        self.answer_body(f"Text.\n\n{block()}\n")

    def pushed(self, *commits):
        """Saves the pushes to the PR branch, the last one first."""
        self.answers[PUSHES] = {"body": [{"after": commit} for commit in commits]}
        self.head = commits[0]

    def answer_body(self, body):
        head = {"sha": self.head, "ref": "fix/a", "repo": {"full_name": "o/r"}}
        self.answers[f"GET {PR}"] = {"body": {"body": body, "head": head}}

    def refresh(self, commit=NEW, name="new", returncode=0):
        """Publishes a summary of a push, and returns the new PR body, or None when it did not change."""
        (self.root / "summary.json").write_text(json.dumps({"summary": callout(name)}))
        return self.run_and_read("refresh.py", commit, "summary.json", returncode)

    def publish(self, commit, *findings, name="review", returncode=0, **changes):
        """Publishes a full review in the same way."""
        result = {"complete": True, "reason": "", "summary": callout(name), "findings": list(findings), "hold": False}
        (self.root / "review.json").write_text(json.dumps(result | changes))
        return self.run_and_read("publish.py", commit, "review.json", returncode)

    def run_and_read(self, script, commit, file, returncode):
        before = len(self.patches())
        self.env["HEAD_SHA"] = commit
        self.done = self.run_script(script, self.root / file)
        self.assertEqual(self.done.returncode, returncode, self.done.stdout + self.done.stderr)
        new = self.patches()[before:]
        if new:
            self.answer_body(new[-1])
        return new[-1] if new else None

    def patches(self):
        return [payload["body"] for method, path, payload in self.log("gh") if (method, path) == ("PATCH", PR)]


class RefreshTest(SummaryTest):
    def test_describes_the_new_head_and_keeps_the_findings(self):
        self.assertEqual(
            self.refresh(),
            f"Text.\n\n{START}\n\n{callout('new')}\n\nFrom the review of commit {OLD}:\n\n{LISTS}\n\n{NOTICE}\n\n{NEWER}\n\n"
            f"Reviewed commit {OLD}.\n\nSummary of commit {NEW}.\n\n{END}\n",
        )

    def test_a_second_push_changes_only_the_summary(self):
        self.pushed(MIDDLE, OLD)
        self.answer_body(f"Text.\n\n{block()}\n")
        first = self.refresh(MIDDLE, "middle")
        self.pushed(NEW, MIDDLE, OLD)
        self.answer_body(first)
        self.assertEqual(self.refresh(), first.replace("The middle", "The new").replace(MIDDLE, NEW))

    def test_a_review_with_no_list_gets_no_heading(self):
        self.answer_body(block(findings=""))
        body = self.refresh()
        self.assertNotIn("From the review", body)
        self.assertIn(f"{callout('new')}\n\n{NOTICE}\n\n{NEWER}\n\nReviewed commit {OLD}.", body)

    def test_keeps_the_notes_about_findings_in_the_run(self):
        note = "The [run](https://github.example/run/1) has 3 more findings that did not fit here."
        self.answer_body(block(findings=f"{NEWER}\n\n{note}"))
        body = self.refresh()
        self.assertIn(f"From the review of commit {OLD}:\n\n{note}", body)
        self.assertEqual(body.count(NEWER), 1)

    def test_a_block_without_the_notice_loses_its_older_faults(self):
        """An older version of the workflow can have listed a security fault there."""
        for findings in (LISTS, LISTS.split("\n\n**Faults")[0], LISTS[LISTS.index("**Faults") :], ""):
            with self.subTest(findings=findings):
                self.answer_body(block(findings=findings, notice=""))
                body = self.refresh()
                self.assertNotIn("An old fault.", body)
                self.assertNotIn("Faults that were there", body)
                self.assertEqual("A fault." in body, "A fault." in findings)
                self.assertEqual(body.count(NOTICE), 1)

    def test_a_private_repository_keeps_its_older_faults(self):
        self.set_event({"repository": {"private": True}})
        self.answer_body(block(notice=""))
        body = self.refresh()
        self.assertIn(LISTS, body)
        self.assertNotIn(NOTICE, body)

    def test_a_push_back_to_the_reviewed_commit(self):
        after_push = self.refresh()
        self.pushed(OLD, NEW, OLD)
        self.answer_body(after_push)
        body = self.refresh(OLD, "last")
        self.assertIn(callout("last"), body)
        self.assertNotIn(NEWER, body)
        self.assertNotIn("Summary of commit", body)
        self.assertNotIn("From the review", body)

    def test_does_not_change_a_body_without_a_complete_review(self):
        bodies = {
            "empty": None,
            "no block": "Text.",
            "incomplete": f"Text.\n\n{WARNING}\n",
            "another format": f"{START}\n\n> [!NOTE]\n>\n> Old.\n\n{END}",
            "author names a commit": f"Text.\n\nReviewed commit {OLD}.",
        }
        for name, body in bodies.items():
            with self.subTest(name):
                self.answer_body(body)
                self.assertIsNone(self.refresh())

    def test_keeps_the_text_of_the_author(self):
        quoted = {
            "a marker joined to the text": ("Fixes #1", "B"),
            "inline": (f"The markers are `{START}` and `{END}`.\n\n", f"\n\nSee `{START}` and `{END}`."),
            "a start on its own line": (f"```\n{START}\n```\n\n", "\n\nB"),
            "an end on its own line": (f"```\n{END}\n```\n\n", f"\n\n{END}\n\nB"),
            "a full block": (f"```\n{block(NEW, name='quoted')}\n```\n\n", "\n\nB"),
            "line endings of the web editor": ("A\r\n\r\n", "\r\n\r\nB\r\n"),
        }
        for name, (before, after) in quoted.items():
            with self.subTest(name):
                lines = "\r\n" if "\r\n" in before else "\n"
                self.answer_body(before + block().replace("\n", lines) + after)
                body = self.refresh()
                self.assertTrue(body.startswith(f"{before}{START}\n\n{callout('new')}"))
                self.assertTrue(body.endswith(f"Summary of commit {NEW}.\n\n{END}{after}"))
                self.assertIn("An old fault.", body)

    def test_a_marker_in_the_summary_does_not_end_the_block(self):
        body = self.refresh(name=END)
        self.assertEqual((body.count(START), body.count(END)), (1, 1))

    def test_does_not_replace_a_summary_of_the_same_commit(self):
        self.publish(NEW)
        self.assertIsNone(self.refresh())

    def test_an_older_refresh_keeps_the_newer_summary(self):
        self.refresh()
        self.assertIsNone(self.refresh(MIDDLE))
        self.assertIn("newer commit", self.done.stdout)

    def test_a_force_push_has_the_order_of_the_pushes(self):
        self.pushed(NEW, OLD, MIDDLE)
        self.answer_body(block(MIDDLE))
        self.assertIn("The old summary.", self.refresh(OLD, "old"))
        self.assertIn(f"Reviewed commit {MIDDLE}.\n\nSummary of commit {OLD}.", self.patches()[-1])
        self.assertIsNone(self.refresh(MIDDLE))

    def test_keeps_the_old_summary_when_github_fails(self):
        for request in (f"GET {PR}", f"PATCH {PR}"):
            with self.subTest(request):
                self.setUp()
                self.answers[request] = {"error": "HTTP 502"}
                self.refresh(returncode=1)
                self.assertIn("::error::", self.done.stdout)
                self.assertIn("HTTP 502", self.done.stdout)


class LateReviewTest(SummaryTest):
    """A full review and a push can write the same body, in either order."""

    def test_a_late_review_keeps_the_newer_summary_and_publishes_its_findings(self):
        self.refresh()
        body = self.publish(MIDDLE, finding(severity="pre_existing", summary="Late fault."), finding(in_diff=True))
        self.assertIn(callout("new"), body)
        self.assertIn(f"From the review of commit {MIDDLE}:\n\n**Faults that were", body)
        self.assertIn("Late fault.", body)
        self.assertNotIn("An old fault.", body)
        self.assertIn(f"{NEWER}\n\nReviewed commit {MIDDLE}.\n\nSummary of commit {NEW}.", body)
        self.assertEqual(len([path for _, path, _ in self.log("gh") if path == f"{PR}/reviews"]), 1)

    def test_a_refresh_after_the_late_review(self):
        self.publish(MIDDLE, finding(severity="pre_existing", summary="Late fault."))
        body = self.refresh()
        self.assertIn(callout("new"), body)
        self.assertIn("Late fault.", body)
        self.assertIn(f"Reviewed commit {MIDDLE}.\n\nSummary of commit {NEW}.", body)

    def test_both_orders_give_the_same_body(self):
        late = finding(severity="pre_existing", summary="Late fault.")
        self.refresh()
        first = self.publish(MIDDLE, late)
        self.answer_body(f"Text.\n\n{block()}\n")
        self.publish(MIDDLE, late)
        self.assertEqual(self.refresh(), first)

    def test_a_review_of_the_head_replaces_the_summary(self):
        self.refresh()
        body = self.publish(NEW)
        self.assertIn(callout("review"), body)
        self.assertIn(f"Reviewed commit {NEW}.", body)
        for text in (OLD, "Summary of commit", NEWER):
            self.assertNotIn(text, body)

    def test_a_late_review_replaces_the_summary_of_an_older_commit(self):
        self.assertIn(callout("review"), self.publish(MIDDLE))

    def test_keeps_the_body_when_the_order_is_unknown(self):
        self.answers[PUSHES] = {"error": "HTTP 502"}
        late = (finding(severity="pre_existing", summary="Late fault."), finding(in_diff=True))
        self.assertIsNone(self.publish(MIDDLE, *late, returncode=1))
        self.assertIn("Late fault.", (self.root / "job-summary").read_text())
        self.assertIn("HTTP 502", self.done.stdout)
        self.assertEqual(len([path for _, path, _ in self.log("gh") if path == f"{PR}/reviews"]), 1)

    def test_a_rerun_of_an_older_review_keeps_the_newer_review(self):
        self.publish(NEW, finding(severity="pre_existing", summary="New fault."))
        late = (finding(severity="pre_existing", summary="Late fault."), finding(in_diff=True))
        self.assertIsNone(self.publish(MIDDLE, *late))
        self.assertIn("Late fault.", (self.root / "job-summary").read_text())
        self.assertEqual(len([path for _, path, _ in self.log("gh") if path == f"{PR}/reviews"]), 1)
        self.assertIsNone(self.publish(MIDDLE, complete=False, reason="It failed.", summary="", returncode=1))

    def test_a_failed_review_shows_the_warning(self):
        self.refresh()
        body = self.publish(MIDDLE, complete=False, reason="It failed.", summary="", returncode=1)
        self.assertIn("**Review did not complete**", body)
        self.assertIsNone(read(body))
        self.assertIsNone(self.refresh())

    def test_a_review_keeps_a_quoted_marker(self):
        before = f"The marker is `{START}`.\n\n```\n{START}\n```"
        self.answer_body(f"{before}\n\n{block()}\n")
        self.assertTrue(self.publish(NEW).startswith(f"{before}\n\n{START}\n\n{callout('review')}"))


if __name__ == "__main__":
    unittest.main()
