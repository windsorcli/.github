import json
import re
import unittest
from pathlib import Path

from fakes import CALLOUT, ScriptTest
from issues import BREAK, MAX_TEXT, MAX_TITLE, clean, marker
from publish import list_items
from summary import END, render

PR = "repos/o/r/pulls/7"
EARLIER = "GET repos/o/r/issues?creator=github-actions%5Bbot%5D&state=all&per_page=100"
SHA = "c" * 40
WORKFLOWS = Path(__file__).parents[2] / ".github" / "workflows"


def bug(line=2, **changes):
    base = {
        "file": "main.txt",
        "line": line,
        "summary": f"The old line {line} is wrong.",
        "title": f"Line {line} gives the wrong text",
        "trigger": f"Read line {line}.",
        "result": "The reader gets the wrong text.",
        "issue": None,
        "closed": False,
    }
    return base | changes


def row(item):
    return list_items("", [item | {"severity": "pre_existing", "failure_scenario": ""}]).splitlines()[-1]


class FileTest(ScriptTest):
    def setUp(self):
        super().setUp()
        self.env |= {"HEAD_SHA": SHA, "GITHUB_SERVER_URL": "https://github.example"}
        self.show(bug(2), bug(3), bug(4), bug(5))
        self.answers |= {
            f"PATCH {PR}": {"body": {}},
            EARLIER: {"body": []},
            "POST repos/o/r/issues": {"body": {"number": 30}},
        }

    def show(self, *bugs, reviewed=SHA, base="main", head="o/r"):
        found = "**Faults that were there before this PR**\n\n" + "\n".join(row(item) for item in bugs)
        body = "The author's text.\n\n" + render(CALLOUT, found, reviewed, reviewed, reviewed) + "\n"
        self.answers[f"GET {PR}"] = {"body": {
            "body": body,
            "head": {"sha": reviewed, "repo": {"full_name": head}},
            "base": {"ref": base, "repo": {"default_branch": "main"}},
        }}

    def file(self, *bugs):
        (self.root / "bugs.json").write_text(json.dumps({"bugs": bugs}))
        return self.run_script("issues.py", self.root / "bugs.json")

    def sent(self, method, path):
        return [payload for m, p, payload in self.log("gh") if (m, p) == (method, path)]

    def filed(self):
        return self.sent("POST", "repos/o/r/issues")

    def body(self):
        return self.sent("PATCH", PR)[-1]["body"]

    def test_files_a_bug_in_the_fixed_form(self):
        done = self.file(bug())
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.filed(), [{
            "title": "Line 2 gives the wrong text",
            "labels": ["bug"],
            "body": "The Claude review of #7 found this bug in code that is older than the PR. Nobody has confirmed it yet."
            f"\n\n**Where:** [`main.txt:2`](https://github.example/o/r/blob/{SHA}/main.txt#L2) at commit {SHA}"
            "\n\n**Branch:** `main`"
            "\n\n**Trigger:** Read line 2."
            "\n\n**Wrong result:** The reader gets the wrong text."
            f"\n\n{marker('7', SHA, bug())}",
        }])

    def test_the_link_replaces_the_text_in_the_pr_body(self):
        before = self.answers[f"GET {PR}"]["body"]["body"]
        self.file(bug())
        link = "- [#30](https://github.example/o/r/issues/30): `main.txt:2`: Line 2 gives the wrong text"
        self.assertEqual(self.body(), before.replace(row(bug()), link))

    def test_links_an_existing_issue_and_files_nothing(self):
        self.assertEqual(self.file(bug(issue=12)).returncode, 0)
        self.assertEqual(self.filed(), [])
        self.assertIn("- [#12](https://github.example/o/r/issues/12): `main.txt:2`: Line 2", self.body())

    def test_says_that_an_existing_issue_is_closed(self):
        self.file(bug(issue=12, closed=True))
        self.assertIn("- [#12](https://github.example/o/r/issues/12) (closed): `main.txt:2`: Line 2", self.body())

    def test_an_issue_of_the_first_run_counts_also_when_the_model_links_it(self):
        mine = {"login": "github-actions[bot]"}
        self.answers[EARLIER] = {"body": [
            {"number": 20 + line, "body": marker("7", SHA, bug(line)), "user": mine, "state": "open"} for line in (2, 3, 4)
        ]}
        self.file(*[bug(line, issue=20 + line) for line in (2, 3, 4)], bug(5))
        self.assertEqual(self.filed(), [])
        self.assertIn(row(bug(5)), self.body())

    def test_warns_when_the_pr_body_has_no_text_of_the_bug(self):
        self.show(bug(3))
        done = self.file(bug(2))
        self.assertEqual(done.returncode, 0)
        self.assertIn("::warning::The PR body does not have the text of the bug of issue 30", done.stdout)
        self.assertEqual(self.sent("PATCH", PR), [])

    def test_files_at_most_three_issues(self):
        self.file(bug(2), bug(3), bug(4), bug(5), bug(6, issue=12))
        self.assertEqual(len(self.filed()), 3)
        self.assertIn(row(bug(5)), self.body())
        self.assertNotIn(row(bug(4)), self.body())

    def test_a_second_run_links_the_issue_of_the_first(self):
        text = f"Text.\n\n{marker('7', SHA, bug())}\n\nA person added this."
        mine, other = {"login": "github-actions[bot]"}, {"login": "stranger"}
        self.answers[EARLIER] = {"body": [{"number": 21, "body": text, "user": mine, "state": "open"}]}
        self.file(bug(2), bug(3), bug(4), bug(5))
        self.assertEqual(len(self.filed()), 2)
        self.assertIn("- [#21]", self.body())
        self.answers[EARLIER] = {"body": [{"number": 21, "body": text, "user": other, "state": "open"},
                                          {"number": 22, "body": None, "user": mine, "state": "open"}]}
        self.file(bug())
        self.assertEqual(len(self.filed()), 3)

    def test_the_issue_of_another_commit_is_not_the_same_bug(self):
        text = marker("7", "d" * 40, bug())
        self.answers[EARLIER] = {"body": [{"number": 21, "body": text, "user": {"login": "github-actions[bot]"}}]}
        self.file(bug())
        self.assertEqual(len(self.filed()), 1)

    def earlier(self, *bugs, state="open"):
        mine = {"login": "github-actions[bot]"}
        self.answers[EARLIER] = {"body": [
            {"number": 21 + n, "body": marker("7", SHA, item), "user": mine, "state": state} for n, item in enumerate(bugs)
        ]}

    def test_a_second_review_of_the_commit_counts_the_issues_of_the_first(self):
        later = [bug(10), bug(20), bug(30)]
        self.show(*later)
        self.earlier(bug(2), bug(3), bug(4))
        self.assertEqual(self.file(*later).returncode, 0)
        self.assertEqual((self.filed(), self.sent("PATCH", PR)), ([], []))
        self.earlier(bug(2), bug(3))
        self.file(*later)
        self.assertEqual(len(self.filed()), 1)

    def test_another_bug_at_the_same_line_gets_its_own_issue(self):
        other = bug(summary="Another fault at this line.")
        self.show(other)
        self.earlier(bug())
        self.file(other)
        self.assertEqual(len(self.filed()), 1)
        self.assertIn("- [#30]", self.body())
        self.assertNotIn("#21", self.body())

    def test_says_that_the_issue_of_an_earlier_run_is_closed(self):
        self.earlier(bug(), state="closed")
        self.file(bug())
        self.assertEqual(self.filed(), [])
        self.assertIn("- [#21](https://github.example/o/r/issues/21) (closed): `main.txt:2`", self.body())

    def test_names_the_release_branch(self):
        self.show(bug(), base="release/v1.0.x")
        self.file(bug())
        self.assertIn("**Branch:** `release/v1.0.x`", self.filed()[0]["body"])

    def test_writes_nothing_for_a_fork_or_another_base_or_a_newer_review(self):
        for changes in ({"head": "stranger/r"}, {"base": "feat/x"}, {"reviewed": "d" * 40}):
            with self.subTest(changes):
                self.show(bug(), **changes)
                self.assertEqual(self.file(bug()).returncode, 0)
                self.assertEqual({method for method, _, _ in self.log("gh")}, {"GET"})

    def test_a_rejected_issue_keeps_the_bug_in_the_pr_body(self):
        self.answers["POST repos/o/r/issues"] = {"error": "HTTP 403"}
        done = self.file(bug(2), bug(3, issue=12))
        self.assertEqual(done.returncode, 1)
        self.assertIn("HTTP 403", done.stdout)
        self.assertIn(row(bug(2)), self.body())
        self.assertIn("- [#12]", self.body())

    def test_a_failed_read_files_nothing(self):
        for path in (f"GET {PR}", EARLIER):
            with self.subTest(path):
                saved, self.answers[path] = self.answers[path], {"error": "HTTP 502"}
                self.assertEqual(self.file(bug()).returncode, 1)
                self.assertEqual((self.filed(), self.sent("PATCH", PR)), ([], []))
                self.answers[path] = saved

    def test_fails_when_github_rejects_the_pr_body(self):
        self.answers[f"PATCH {PR}"] = {"error": "HTTP 422"}
        self.assertEqual(self.file(bug()).returncode, 1)

    def test_a_malformed_result_files_nothing(self):
        for text in ("{", "[]", "{}", '{"bugs": [1]}', json.dumps({"bugs": [bug(line="2")]}), json.dumps({"bugs": [bug(issue="1")]})):
            with self.subTest(text=text):
                (self.root / "bugs.json").write_text(text)
                self.assertEqual(self.run_script("issues.py", self.root / "bugs.json").returncode, 1)
        self.assertEqual(self.log("gh"), [])

    def test_keeps_the_line_ends_of_an_edited_body(self):
        answer = self.answers[f"GET {PR}"]["body"]
        answer["body"] = answer["body"].replace("\n", "\r\n")
        self.file(bug())
        self.assertIn("- [#30]", self.body())
        self.assertNotIn(row(bug()), self.body())

    def test_prints_no_text_of_a_bug(self):
        done = self.file(bug(title="Secret title\n::error::x", trigger="::error::x", result="Secret result", file="a\n::error::b"))
        self.assertNotIn("Secret", done.stdout + done.stderr)
        self.assertNotIn("::error::", done.stdout)


class CleanTest(unittest.TestCase):
    def test_nothing_is_active(self):
        cases = {
            "@person and @org/team": f"@{BREAK}person and @{BREAK}org/team",
            "fixes #12 and o/r#3": f"fixes #{BREAK}12 and o/r#{BREAK}3",
            "GH-12": f"GH-{BREAK}12",
            "&#64;person &lt;": f"&{BREAK}#{BREAK}64;person &{BREAK}lt;",
            "<img src=x> <!-- x -->": f"<{BREAK}img src=x> <{BREAK}!-- x -->",
            "[a](b) ![a][b]": f"[a]{BREAK}(b) ![a]{BREAK}[b]",
            "https://x.test www.x.test": f"https:{BREAK}//x.test www{BREAK}.x.test",
        }
        for text, expected in cases.items():
            with self.subTest(text):
                self.assertEqual(clean(text, 200), expected)

    def test_a_commit_sha_is_no_link(self):
        for sha in ("3d3c42e", "3D3C42E5AAC5", "3d3c42e5aac5ba805825da76410c181273ba90b1"):
            with self.subTest(sha):
                cleaned = clean(f"At _{sha}_, (#{sha}).", 200)
                self.assertEqual(cleaned.replace(BREAK, ""), f"At _{sha}_, (#{sha}).")
                self.assertNotRegex(cleaned, "[0-9A-Fa-f]{7}")
        for text in ("Run `git show 3d3c42e5`.", "3d3c42 is short", "x3d3c42e5 is a name", "Set 2147483648 bytes", "a" * 41):
            with self.subTest(text):
                self.assertEqual(clean(text, 200), text)

    def test_a_command_in_a_code_span_stays(self):
        text = "Run `curl https://x.test/a` or `npm i pkg@1.2 <x> #3`."
        self.assertEqual(clean(text, 200), text)

    def test_only_a_plain_code_span_stays(self):
        for text in ("a ` @person", "`a` @person `b`", r"\`@person`", "``@person` ``", "`a @person", "`` `@person"):
            with self.subTest(text):
                self.assertIn(f"@{BREAK}person", clean(text, 200))
        self.assertIn(f"@{BREAK}person", clean("`" + "x" * 90 + "@person" + "y" * 90 + "`", 120))

    def test_a_marker_in_a_code_span_is_no_marker(self):
        self.assertNotIn("<!--", clean(f"`{END}` and `{marker('7', SHA, bug())}`", 300))

    def test_ordinary_text_stays(self):
        text = "Run `a && b | c[0]` on line 3: it gives `x.y: z` (not 4) & stops. # no"
        self.assertEqual(clean(text, 200), text)

    def test_is_one_line_of_limited_length(self):
        self.assertEqual(clean("a\n::error::b\r\n\n# c\u2028d\x1b[1m", 99), "a ::error::b # c d[1m")
        self.assertEqual(clean("a\u202eb\u200bc", 99), "abc")
        self.assertEqual(len(clean("x" * 2000, MAX_TEXT)), MAX_TEXT)
        self.assertEqual(len(clean("x" * 2000, MAX_TITLE)), MAX_TITLE)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.review = (WORKFLOWS / "claude-review.yaml").read_text()
        self.text = (WORKFLOWS / "claude-review-issues.yaml").read_text()
        jobs = self.text[self.text.index("\njobs:\n") :]
        self.jobs = dict(re.findall(r"^  ([a-z-]+):\n((?:(?:    .*)?\n)+)", jobs, re.MULTILINE))

    def test_no_job_has_both_the_key_and_a_write_token(self):
        self.assertEqual(set(self.jobs), {"compare", "file"})
        self.assertNotIn(": write", self.jobs["compare"])
        self.assertNotIn("secrets.", self.jobs["file"])
        self.assertNotIn("bugs.py", self.jobs["file"])

    def test_no_step_has_both_tokens(self):
        for step in self.jobs["compare"].split("      - name: "):
            self.assertFalse("github.token" in step and "secrets." in step)

    def test_the_review_needs_no_new_permission(self):
        self.assertNotIn("issues:", self.review.split("\njobs:\n")[1])

    def test_each_checkout_is_the_commit_of_the_workflow(self):
        for name, text in self.jobs.items():
            with self.subTest(name):
                self.assertEqual(text.count("actions/checkout@"), 1)
                self.assertIn("repository: ${{ job.workflow_repository }}\n          ref: ${{ job.workflow_sha }}", text)

    def test_no_script_has_an_expression_in_it(self):
        for line in re.findall(r"^ +run: .*$", self.text, re.MULTILINE):
            self.assertNotIn("${{", line)

    def test_the_two_workflows_agree(self):
        pin = re.compile(r"CLAUDE_(?:VERSION|SHA256): .*|CHECK_MODEL: .*")
        self.assertEqual(sorted(pin.findall(self.text)), sorted(pin.findall(self.review)))
        for name in ("artifact", "pr-number", "head-sha"):
            self.assertIn(f"value: ${{{{ jobs.review.outputs.{name} }}}}", self.review)
        group = "group: claude-review-body-${{ "
        self.assertEqual(self.review.count(group), 2)
        self.assertIn(group + "inputs.pr-number }}\n      queue: max", self.jobs["file"])


if __name__ == "__main__":
    unittest.main()
