"""Checks the start conditions and the trust boundary in claude-review.yaml."""

import copy
import json
import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).parents[2] / ".github" / "workflows"
WORKFLOW = (WORKFLOWS / "claude-review.yaml").read_text()
CALLER = (WORKFLOWS / "claude-code-review.yaml").read_text()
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


def evaluate(expression, github):
    """Evaluates an expression, for the few operators that the workflow uses."""

    def look_up(match):
        values = [github if match[1] == "github" else github.get("inputs", {})]
        for name in match[2].split("."):
            if name == "*":
                values = values[0] or []
            else:
                values = [value.get(name) if isinstance(value, dict) else None for value in values]
        return repr(values if "*" in match[2] else values[0] if values[0] != {} else True)

    code = re.sub(r"!(?!=)", " not ", expression.replace("&&", " and ").replace("||", " or "))
    code = re.sub(r"\b(github|inputs)\.([a-z_.*-]+)", look_up, code)
    functions = {
        "contains": lambda items, item: item in items,
        "startsWith": lambda text, start: (text or "").startswith(start),
        "fromJSON": lambda text: json.loads(text, strict=False),
        "format": lambda text, value: text.replace("{0}", value or ""),
    }
    return eval(" ".join(code.split()), {"__builtins__": {}}, functions)


def starts(job, github):
    return bool(evaluate(re.search(r"^    if: >-\n((?:      .*\n)+)", JOBS[job], re.MULTILINE)[1], github))


def group(github):
    text = re.search(r"^  group: >-\n((?:    .*\n)+)", WORKFLOW, re.MULTILINE)[1]
    return re.sub(r"\$\{\{(.*?)\}\}", lambda match: str(evaluate(match[1], github)), text, flags=re.DOTALL).strip()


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
        for body in ("/review opus", "/review again", "/review\r\nplease", "/review\nplease"):
            self.assert_starts(changed(COMMENT_EVENT, "comment.body", body), "review")
        for body in ("/reviewers", "/reviewed, thanks", "Please run /review", ""):
            self.assert_starts(changed(COMMENT_EVENT, "comment.body", body))
        for association in ("NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR"):
            self.assert_starts(changed(COMMENT_EVENT, "comment.author_association", association))
        self.assert_starts(changed(COMMENT_EVENT, "issue.pull_request", None))

    def test_a_dispatch(self):
        self.assert_starts({"event_name": "workflow_dispatch", "repository": "o/r", "event": {}}, "review")


class ConcurrencyTest(unittest.TestCase):
    def test_all_reviews_of_a_pr_share_a_group(self):
        opened = changed(PR_EVENT, "pull_request.number", 7)
        comment = changed(COMMENT_EVENT, "issue.number", 7)
        dispatch = {"event_name": "workflow_dispatch", "event": {}, "inputs": {"pr-number": "7"}, "run_id": 1}
        self.assertEqual({group(event) for event in (opened, comment, dispatch)}, {"claude-review-7-review"})
        self.assertEqual(group(changed(opened, "action", "synchronize")), "claude-review-7-threads")

    def test_another_comment_has_its_own_group(self):
        comment = changed(COMMENT_EVENT, "issue.number", 7) | {"run_id": 99}
        for path, value in (("comment.body", "Thanks!"), ("comment.body", "/reviewed"), ("comment.author_association", "NONE")):
            with self.subTest(path):
                self.assertEqual(group(changed(comment, path, value)), "claude-review-99-review")


class PushTest(unittest.TestCase):
    """A push has two parts, and a failure of one does not stop the other."""

    def steps(self, job):
        return dict(re.findall(r"^      - name: (.*)\n((?:(?:        .*)?\n)+)", JOBS[job], re.MULTILINE))

    def test_each_writer_needs_only_its_own_artifact(self):
        for job, output in (("resolve-threads", "threads"), ("refresh-summary", "summary")):
            with self.subTest(job):
                condition = f"if: ${{{{ !cancelled() && needs.check-threads.outputs.{output} != '' }}}}"
                self.assertIn(condition, JOBS[job])

    def test_the_summary_runs_after_a_failed_thread_check(self):
        steps = self.steps("check-threads")
        self.assertIn("if: ${{ !cancelled() && steps.install.outcome == 'success' && "
                      "steps.prepare.outputs.refresh == 'true' }}", steps["Summarize the PR"])
        self.assertIn("if: ${{ !cancelled() && steps.summary.outcome == 'success' }}", steps["Upload the summary"])

    def test_the_two_writers_of_the_body_share_a_queue(self):
        queues = [re.search(r"^    concurrency:\n((?:      .*\n)+)", JOBS[job], re.MULTILINE)[1]
                  for job in ("publish", "refresh-summary")]
        self.assertEqual(queues[0].replace("needs.review.", "needs.check-threads."), queues[1])
        self.assertIn("queue: max", queues[0])


class TrustTest(unittest.TestCase):
    def test_no_job_has_both_the_key_and_a_token_that_writes_to_the_repository(self):
        jobs = {"review", "publish", "refuse", "check-threads", "resolve-threads", "refresh-summary"}
        self.assertEqual(set(JOBS), jobs)
        for name, text in JOBS.items():
            with self.subTest(name):
                writes = set(re.findall(r"^      ([a-z-]+): write$", text, re.MULTILINE)) - {"security-events"}
                self.assertNotEqual("secrets." in text, bool(writes))
                self.assertEqual("secrets." in text, "model.py" in text)

    def test_a_job_that_reads_the_pr_cannot_write_to_the_repository(self):
        for name, text in JOBS.items():
            with self.subTest(name):
                granted = re.search(r"^    permissions:\n((?:      .*\n)+)", text, re.MULTILINE)[1].split("\n")[:-1]
                if "prepare.py" in text or "model.py" in text:
                    alerts = ["      security-events: write"] if name == "review" else []
                    self.assertEqual(granted, ["      contents: read", "      pull-requests: read", *alerts])
                else:
                    self.assertNotIn("      security-events: write", granted)
        self.assertIn("\npermissions: {}\n", WORKFLOW)

    def test_the_step_with_the_key_has_no_token(self):
        """The CLI gets the environment of its step."""
        steps = [step for text in JOBS.values() for step in text.split("      - name: ")[1:]]
        with_key = [step for step in steps if "secrets." in step]
        self.assertEqual(len(with_key), 3)
        for step in with_key:
            self.assertNotIn("github.token", step)
            self.assertIn("model.py", step)
        self.assertNotRegex(WORKFLOW[: WORKFLOW.index("\njobs:\n")], r"github\.token|\$\{\{ secrets\.")

    def test_the_private_faults_leave_the_review_job_only_through_code_scanning(self):
        self.assertEqual(WORKFLOW.count("private.json"), 2)
        steps = JOBS["review"].split("      - name: ")[1:]
        model, upload = [step for step in steps if "private.json" in step]
        self.assertIn("model.py review ", model)
        self.assertEqual(steps[-1], upload)
        self.assertIn('run: python3 .claude-review/scripts/review/alerts.py "$RUNNER_TEMP/private.json"\n', upload)
        self.assertNotIn("secrets.", upload)
        artifacts = [step for step in steps if "actions/upload-artifact@" in step]
        self.assertEqual(re.findall(r"^          path: (.*)$", "".join(artifacts), re.MULTILINE),
                         ["${{ runner.temp }}/review.json"])

    def test_the_upload_starts_in_each_review(self):
        """A condition on the faults would show in the run that there is one."""
        upload = JOBS["review"].split("      - name: Upload to code scanning\n")[1]
        self.assertTrue(upload.startswith(
            "        if: ${{ !cancelled() && steps.model.outputs.written == 'true' }}\n"))

    def test_the_caller_gives_each_permission(self):
        for name, access in re.findall(r"^      ([a-z-]+): (write)$", "".join(JOBS.values()), re.MULTILINE):
            self.assertIn(f"      {name}: {access}\n", CALLER)

    def test_the_caller_files_the_older_bugs(self):
        """The second job has only the permissions of the workflow that it calls."""
        review, issues = CALLER.split("\njobs:\n")[1].split("\n  issues:\n")
        self.assertNotIn("issues: write", review)
        self.assertIn("    needs: review\n    if: ${{ !cancelled() && needs.review.outputs.artifact != '' }}\n", issues)
        self.assertIn("    uses: ./.github/workflows/claude-review-issues.yaml\n", issues)
        called = (WORKFLOWS / "claude-review-issues.yaml").read_text()
        granted = set(re.findall(r"^      ([a-z-]+: (?:read|write))$", issues, re.MULTILINE))
        needed = set(re.findall(r"^      ([a-z-]+: (?:read|write))$", called, re.MULTILINE))
        self.assertEqual(granted, needed - {"issues: read", "pull-requests: read"})

    def test_a_fork_is_refused_by_default(self):
        self.assertRegex(WORKFLOW, r"allow-forks:\n        description: .*\n        type: boolean\n        default: false\n")
        self.assertNotIn("allow-forks", CALLER)

    def test_a_refusal_is_written_only_for_a_comment(self):
        condition = "if: ${{ !cancelled() && github.event_name == 'issue_comment' && needs.review.outputs.refusal != '' }}"
        self.assertIn(condition, JOBS["refuse"])

    def test_each_checkout_is_the_commit_of_the_workflow(self):
        for name, text in JOBS.items():
            with self.subTest(name):
                self.assertEqual(text.count("actions/checkout@"), 1)
                self.assertIn("repository: ${{ job.workflow_repository }}\n          ref: ${{ job.workflow_sha }}", text)

    def test_no_script_has_an_expression_in_it(self):
        for line in re.findall(r"^ +run: .*$", WORKFLOW, re.MULTILINE):
            self.assertNotIn("${{", line)


SUMMARY = (WORKFLOWS / "claude-review-summary.yaml").read_text()
SUMMARY_JOBS = dict(re.findall(r"^  ([a-z-]+):\n((?:(?:    .*)?\n)+)", SUMMARY[SUMMARY.index("\njobs:\n") :], re.MULTILINE))


class SummaryWorkflowTest(unittest.TestCase):
    """The workflow for a repository that wants only the description."""

    def condition(self, github):
        text = re.search(r"^    if: >-\n((?:      .*\n)+)", SUMMARY_JOBS["summarize"], re.MULTILINE)[1]
        return bool(evaluate(text, github))

    def test_starts_where_a_review_or_a_push_check_starts(self):
        events = [PR_EVENT, COMMENT_EVENT, {"event_name": "workflow_dispatch", "repository": "o/r", "event": {}}]
        events += [changed(PR_EVENT, "action", action) for action in ("ready_for_review", "synchronize")]
        events += [changed(PR_EVENT, path, value) for path, value in (
            ("pull_request.draft", True),
            ("pull_request.head.repo", {"full_name": "stranger/r"}),
            ("pull_request.user.type", "Bot"),
            ("pull_request.labels", [{"name": "dependencies"}]),
        )]
        events += [changed(COMMENT_EVENT, "comment.body", "Thanks!"), changed(COMMENT_EVENT, "comment.author_association", "NONE")]
        for event in events:
            with self.subTest(event):
                self.assertEqual(self.condition(event), starts("review", event) or starts("check-threads", event))

    def test_only_a_run_that_starts_joins_the_group_of_the_pr(self):
        def group_of(github):
            text = re.search(r"^  group: >-\n((?:    .*\n)+)", SUMMARY, re.MULTILINE)[1]
            return re.sub(r"\$\{\{(.*?)\}\}", lambda m: str(evaluate(m[1], github)), text, flags=re.DOTALL).strip()

        push = changed(changed(PR_EVENT, "action", "synchronize"), "pull_request.number", 7) | {"run_id": 99}
        comment = changed(COMMENT_EVENT, "issue.number", 7) | {"run_id": 99}
        self.assertEqual({group_of(push), group_of(comment)}, {"claude-summary-7"})
        for path, value in (
            ("pull_request.draft", True),
            ("pull_request.head.repo", {"full_name": "stranger/r"}),
            ("pull_request.user.type", "Bot"),
            ("pull_request.labels", [{"name": "dependencies"}]),
        ):
            with self.subTest(path):
                self.assertEqual(group_of(changed(push, path, value)), "claude-summary-99")


        writes = re.findall(r"^      ([a-z-]+): write$", "".join(SUMMARY_JOBS.values()), re.MULTILINE)
        self.assertEqual(writes, ["pull-requests"])
        self.assertIn("\npermissions: {}\n", SUMMARY)

    def test_only_the_job_without_write_access_runs_the_model(self):
        self.assertEqual(set(SUMMARY_JOBS), {"summarize", "write"})
        summarize, write = SUMMARY_JOBS["summarize"], SUMMARY_JOBS["write"]
        self.assertNotIn(": write", summarize)
        self.assertIn("model.py", summarize)
        for text in ("model.py", "secrets."):
            self.assertNotIn(text, write)
        (with_key,) = [step for step in summarize.split("      - name: ") if "secrets." in step]
        self.assertNotIn("github.token", with_key)

    def test_has_the_model_and_the_cli_of_the_review(self):
        for name in ("CHECK_MODEL", "EFFORT", "MAX_TURNS", "CHECK_BUDGET_USD", "CLAUDE_VERSION", "CLAUDE_SHA256"):
            pattern = rf"^  {name}: .*$"
            self.assertEqual(re.findall(pattern, SUMMARY, re.MULTILINE), re.findall(pattern, WORKFLOW, re.MULTILINE), name)

    def test_each_checkout_is_the_commit_of_the_workflow_and_no_script_has_an_expression(self):
        for text in SUMMARY_JOBS.values():
            self.assertIn("repository: ${{ job.workflow_repository }}\n          ref: ${{ job.workflow_sha }}", text)
        for line in re.findall(r"^ +run: .*$", SUMMARY, re.MULTILINE):
            self.assertNotIn("${{", line)


if __name__ == "__main__":
    unittest.main()
