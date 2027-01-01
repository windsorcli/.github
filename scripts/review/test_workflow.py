"""Checks the start conditions and the trust boundary in claude-review.yaml."""

import copy
import re
import unittest
from pathlib import Path

WORKFLOW = (Path(__file__).parents[2] / ".github" / "workflows" / "claude-review.yaml").read_text()
JOBS = dict(re.findall(r"^  ([a-z-]+):\n((?:(?:    .*)?\n)+)", WORKFLOW[WORKFLOW.index("\njobs:\n") :], re.MULTILINE))

PR_EVENT = {
    "event_name": "pull_request",
    "repository": "o/r",
    "event": {
        "action": "opened",
        "pull_request": {
            "draft": False,
            "head": {"repo": {"full_name": "o/r"}},
            "user": {"type": "User"},
            "labels": [{"name": "feature"}],
        },
    },
}
COMMENT_EVENT = {
    "event_name": "issue_comment",
    "repository": "o/r",
    "event": {
        "action": "created",
        "issue": {"pull_request": {}},
        "comment": {"body": "/review", "author_association": "MEMBER"},
    },
}


def changed(event, path, value):
    event = copy.deepcopy(event)
    *parents, last = path.split(".")
    item = event["event"]
    for parent in parents:
        item = item[parent]
    item[last] = value
    return event


def starts(job, github):
    """Evaluates the `if` of a job, for the few operators that the workflow uses."""
    condition = re.search(r"^    if: >-\n((?:      .*\n)+)", JOBS[job], re.MULTILINE)[1]

    def look_up(match):
        values = [github]
        for name in match[1].split("."):
            if name == "*":
                values = values[0] or []
            else:
                values = [value.get(name) if isinstance(value, dict) else None for value in values]
        return repr(values if "*" in match[1] else values[0] if values[0] != {} else True)

    code = re.sub(r"!(?!=)", " not ", condition.replace("&&", " and ").replace("||", " or "))
    code = re.sub(r"github\.([a-z_.*]+)", look_up, code)
    functions = {
        "contains": lambda items, item: item in items,
        "startsWith": lambda text, start: (text or "").startswith(start),
        "fromJSON": lambda text: re.findall(r'"(\w+)"', text),
    }
    return bool(eval(" ".join(code.split()), {"__builtins__": {}}, functions))


class StartTest(unittest.TestCase):
    def assert_starts(self, event, *jobs):
        self.assertEqual([job for job in ("review", "check-threads") if starts(job, event)], list(jobs))

    def test_opened_and_ready(self):
        self.assert_starts(PR_EVENT, "review")
        self.assert_starts(changed(PR_EVENT, "action", "ready_for_review"), "review")

    def test_a_push_checks_only_the_threads(self):
        self.assert_starts(changed(PR_EVENT, "action", "synchronize"), "check-threads")

    def test_skips(self):
        changes = {
            "pull_request.draft": True,
            "pull_request.head.repo": {"full_name": "stranger/r"},
            "pull_request.user.type": "Bot",
            "pull_request.labels": [{"name": "feature"}, {"name": "dependencies"}],
        }
        for path, value in (*changes.items(), ("pull_request.head.repo", None)):
            for action in ("opened", "synchronize"):
                with self.subTest(path=path, action=action):
                    self.assert_starts(changed(changed(PR_EVENT, "action", action), path, value))

    def test_a_review_comment(self):
        self.assert_starts(COMMENT_EVENT, "review")
        for association in ("NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR"):
            self.assert_starts(changed(COMMENT_EVENT, "comment.author_association", association))
        self.assert_starts(changed(COMMENT_EVENT, "comment.body", "Please run /review"))
        self.assert_starts(changed(COMMENT_EVENT, "issue.pull_request", None))

    def test_a_dispatch(self):
        self.assert_starts({"event_name": "workflow_dispatch", "repository": "o/r", "event": {}}, "review")


class TrustTest(unittest.TestCase):
    def test_no_job_has_both_the_key_and_a_write_token(self):
        self.assertEqual(set(JOBS), {"review", "publish", "check-threads", "resolve-threads"})
        for name, text in JOBS.items():
            with self.subTest(name):
                self.assertNotEqual("secrets." in text, ": write" in text)
                self.assertEqual("secrets." in text, "model.py" in text)

    def test_each_checkout_is_the_commit_of_the_workflow(self):
        for name, text in JOBS.items():
            with self.subTest(name):
                self.assertEqual(text.count("actions/checkout@"), 1)
                self.assertIn("repository: ${{ job.workflow_repository }}\n          ref: ${{ job.workflow_sha }}", text)

    def test_no_script_has_an_expression_in_it(self):
        for line in re.findall(r"^ +run: .*$", WORKFLOW, re.MULTILINE):
            self.assertNotIn("${{", line)


if __name__ == "__main__":
    unittest.main()
