import json
import json
import os
import shutil
import subprocess
import unittest

from fakes import CALLOUT, ScriptTest, thread, thread_page
from summary import END, START, render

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

    def git(self, *arguments, repo=None, **options):
        command = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments]
        options |= {"cwd": repo or self.repo, "check": True, "capture_output": True, "text": True}
        return subprocess.run(command, **options).stdout.strip()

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

    def answer_fork(self, permission="write"):
        """Saves the answers for a /review comment on a PR from a fork, which the caller allows."""
        self.env |= {"ALLOW_FORKS": "true", "COMMENTED_AT": COMMENTED, "COMMENTER": "someone"}
        self.answer_pr(head_repo="stranger/r")
        self.answer_push("2027-01-01T11:59:59Z", repo="stranger/r")
        self.answers["GET repos/o/r/collaborators/someone/permission"] = {"body": {"permission": permission}}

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

    def test_a_summary_reads_no_thread_and_no_shared_file(self):
        (self.repo / ".github" / "workflows").mkdir(parents=True)
        self.write(".github/workflows/a.yaml", "uses: windsorcli/.github/.github/workflows/b.yaml@v1.0.0\n")
        self.head = self.commit("workflow")
        self.answer_pr()
        done = self.prepare("--summary")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.outputs(), {"pr-number": "7", "head-sha": self.head})
        self.assertEqual(json.loads((self.workspace / "threads.json").read_text()), [])
        self.assertFalse((self.workspace / "shared").exists())
        self.assertNotIn("graphql", [path for _, path, _ in self.log("gh")])

    def test_a_summary_of_a_pr_from_a_fork_is_refused(self):
        self.answer_pr(head_repo="stranger/r")
        self.assert_stopped(self.prepare("--summary"), "is from a fork")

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

    def assert_refused(self, done, text):
        self.assert_stopped(done, text)
        self.assertIn(text, self.outputs()["refusal"])
        self.assertIn(f"::error::{self.outputs()['refusal']}\n", done.stdout)

    def test_refuses_a_fork(self):
        self.answer_fork()
        for value in (None, "", "false"):
            with self.subTest(value):
                self.env["ALLOW_FORKS"] = value or ""
                if value is None:
                    del self.env["ALLOW_FORKS"]
                self.assert_refused(self.prepare(), "this repository does not review a PR from a fork")

    def test_refuses_a_deleted_fork(self):
        self.env["ALLOW_FORKS"] = "true"
        self.answer_pr(head_repo=None)
        self.assert_refused(self.prepare(), "is from a fork")

    def test_accepts_a_fork_when_the_caller_allows_it(self):
        for permission in ("write", "admin"):
            with self.subTest(permission):
                shutil.rmtree(self.workspace, ignore_errors=True)
                self.answer_fork(permission)
                self.assertEqual(self.prepare().returncode, 0)
                self.assertEqual(self.outputs()["head-sha"], self.head)
                self.assertNotIn("refusal", self.outputs())

    def test_refuses_a_fork_for_a_person_who_cannot_write(self):
        for permission in ("read", "none"):
            with self.subTest(permission):
                self.answer_fork(permission)
                self.assert_refused(self.prepare(), "Only a person with write access")

    def test_refuses_a_fork_when_github_does_not_answer_a_check(self):
        for part in ("collaborators", "activity"):
            with self.subTest(part):
                self.answer_fork()
                path = next(path for path in self.answers if part in path)
                self.answers[path] = {"error": "HTTP 403"}
                done = self.prepare()
                self.assert_refused(done, "GitHub did not answer a check")
                self.assertIn("HTTP 403", done.stdout)
                self.assertNotIn("HTTP 403", self.outputs()["refusal"])

    def test_refuses_a_push_to_the_fork_after_the_comment(self):
        self.answer_fork()
        self.answer_push("2027-01-01T12:00:01Z", repo="stranger/r")
        self.assert_refused(self.prepare(), "pushed after the /review comment")

    def test_reviews_the_commit_that_it_checked(self):
        """The branch moves after the check. The script fetches the commit by its SHA, so the new one stays out."""
        self.answer_fork()
        self.write("main.txt", "later\n")
        self.commit("later")
        self.assertEqual(self.prepare().returncode, 0)
        self.assertEqual((self.workspace / "head" / "main.txt").read_text(), "one\ntwo\n")
        self.assertNotIn("later", (self.workspace / "diff.patch").read_text())

    def test_keeps_the_files_of_the_pr_in_head(self):
        """The model starts in the workspace, so a configuration file of the PR must not be at its top."""
        for name in (".claude/settings.json", ".mcp.json", ".gitconfig", ".gitmodules", "threads.json", "missing.txt"):
            (self.repo / name).parent.mkdir(exist_ok=True)
            self.write(name, "from the pr\n")
        self.write("CLAUDE.md", "from the pr\n")
        self.answer_fork()
        self.answer_pr(head_repo="stranger/r", sha=self.commit("configuration"))
        self.answer_push("2027-01-01T11:59:59Z", sha=self.git("rev-parse", "HEAD"), repo="stranger/r")
        self.assertEqual(self.prepare().returncode, 0)
        names = sorted(path.name for path in self.workspace.iterdir())
        self.assertEqual(names, ["diff.patch", "head", "rules", "threads.json"])
        self.assertEqual((self.workspace / "threads.json").read_text(), "[]")
        self.assertEqual((self.workspace / "rules" / "CLAUDE.md").read_text(), "base rules\n")

    def test_runs_no_filter_or_hook_for_the_files_of_the_pr(self):
        """The runner has Git filters in its own configuration, such as the one of Git LFS."""
        command = f"touch {self.root}/ran; cat"
        for name in ("clean", "smudge", "textconv"):
            section = "diff" if name == "textconv" else "filter"
            self.git("config", "--file", self.root / ".gitconfig", f"{section}.x.{name}", command)
        self.write(".gitattributes", "* filter=x diff=x\n")
        self.answer_pr(sha=self.commit("filter"))
        (self.root / "ran").unlink(missing_ok=True)
        self.assertEqual(self.prepare().returncode, 0)
        self.assertFalse((self.root / "ran").exists())

    def test_refuses_a_path_outside_of_head(self):
        blob = self.git("rev-parse", "HEAD:main.txt")
        for folder in ("..", ".git"):
            with self.subTest(folder):
                shutil.rmtree(self.workspace, ignore_errors=True)
                inner = self.git("mktree", input=f"100644 blob {blob}\tescaped.txt\n")
                tree = self.git("mktree", input=f"040000 tree {inner}\t{folder}\n")
                self.answer_pr(sha=self.git("commit-tree", tree, "-p", self.head, "-m", "escape"))
                self.assertEqual(self.prepare().returncode, 1)
                self.assertNotIn("head-sha", self.outputs())
                self.assertEqual(list(self.root.rglob("escaped.txt")), [])

    def test_accepts_a_push_before_the_comment(self):
        self.env["COMMENTED_AT"] = COMMENTED
        self.answer_push("2027-01-01T11:59:59Z")
        self.assertEqual(self.prepare().returncode, 0)

    def test_refuses_a_push_after_the_comment(self):
        self.env["COMMENTED_AT"] = COMMENTED
        self.answer_push("2027-01-01T12:00:01Z")
        self.assert_refused(self.prepare(), "pushed after the /review comment")

    def test_refuses_a_head_with_no_known_push(self):
        self.env["COMMENTED_AT"] = COMMENTED
        self.answer_push("2027-01-01T11:00:00Z", sha="0" * 40)
        self.assert_refused(self.prepare(), "does not show when")

    def test_needs_no_access_check_for_a_branch_of_the_repository(self):
        self.env |= {"COMMENTED_AT": COMMENTED, "COMMENTER": "someone"}
        self.answer_push("2027-01-01T11:59:59Z")
        self.assertEqual(self.prepare().returncode, 0)
        self.assertFalse([path for _, path, _ in self.log("gh") if "collaborators" in path])

    def test_writes_the_refusal_on_the_pr(self):
        self.env["REFUSAL"] = "PR 7 is from a fork."
        self.answers["POST repos/o/r/issues/7/comments"] = {"body": {}}
        self.assertEqual(self.run_script("refuse.py").returncode, 0)
        text = "> [!WARNING]\n> **Review did not start**\n>\n> PR 7 is from a fork."
        self.assertEqual(self.log("gh"), [["POST", "repos/o/r/issues/7/comments", {"body": text}]])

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

    def test_gives_no_line_for_a_comment_on_a_file(self):
        self.answers["POST threads None"] = thread_page([thread(1), thread(2, line=1, subject="FILE")])
        self.prepare()
        self.assertEqual([row["line"] for row in json.loads((self.workspace / "threads.json").read_text())], [2, None])

    def test_ignores_the_threads_of_other_workflows(self):
        old = "**Title**\n\n_High Severity_ · `main.txt:2`"
        self.answers["POST threads None"] = thread_page([thread(1, body="Lint: too long."), thread(2, body=old)])
        self.prepare()
        threads = json.loads((self.workspace / "threads.json").read_text())
        self.assertEqual([item["id"] for item in threads], ["PRRT_2"])

    def reviewed(self, commit):
        return f"Text.\n\n{render(CALLOUT, commit, commit)}\n"

    def reviewed_before(self, commit):
        """The form of an older version."""
        return f"Text.\n\n{START}\n\n{CALLOUT}\n\nReviewed commit {commit}.\n\n{END}\n"

    def test_lists_only_open_threads_for_a_push(self):
        self.answers["POST threads None"] = thread_page([thread(1), thread(2, "github-actions", "person")])
        self.prepare("--push")
        threads = json.loads((self.workspace / "threads.json").read_text())
        self.assertEqual([item["id"] for item in threads], ["PRRT_1"])
        self.assertEqual((self.outputs()["open-threads"], self.outputs()["refresh"]), ("1", "false"))

    def test_a_push_with_no_open_thread_refreshes_the_summary(self):
        expected = {"pr-number": "7", "open-threads": "0", "refresh": "true", "head-sha": self.head}
        for form in (self.reviewed, self.reviewed_before):
            with self.subTest(form.__name__):
                shutil.rmtree(self.workspace, ignore_errors=True)
                self.answer_pr(body=form("a" * 40))
                self.assertEqual(self.prepare("--push").returncode, 0)
                self.assertEqual(self.outputs(), expected)
                self.assertIn("+two", (self.workspace / "diff.patch").read_text())

    def test_a_push_with_nothing_to_do_stops_early(self):
        warning = self.reviewed(self.head).replace("[!NOTE]", "[!WARNING]")
        for name, body in {
            "no body": None,
            "no block": "Text.",
            "incomplete review": warning,
            "summary of the head": self.reviewed(self.head),
            "summary of the head in an older form": self.reviewed_before(self.head),
        }.items():
            with self.subTest(name):
                self.answer_pr(body=body)
                self.assertEqual(self.prepare("--push").returncode, 0)
                self.assertEqual(self.outputs(), {"pr-number": "7", "open-threads": "0", "refresh": "false"})
                self.assertFalse(self.workspace.exists())

    def share(self, files, *tags):
        """Commits files to the main branch of the shared repository, and returns the SHA."""
        shared = self.root / "windsorcli" / ".github.git"
        if not shared.exists():
            shared.mkdir(parents=True)
            self.git("init", "--quiet", "--initial-branch=main", repo=shared)
        for name, text in files.items():
            (shared / name).parent.mkdir(parents=True, exist_ok=True)
            (shared / name).write_text(text)
        self.git("add", "--all", repo=shared)
        self.git("commit", "--quiet", "--allow-empty", "--message", "shared", repo=shared)
        for tag in tags:
            self.git("tag", tag, repo=shared)
        return self.git("rev-parse", "HEAD", repo=shared)

    def use(self, *refs, name=".github/workflows/ci.yaml", form="uses: windsorcli/.github/.github/workflows/a.yaml@{}"):
        """Commits a file that uses the shared repository at each ref to the PR."""
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        self.write(name, "".join(form.format(ref) + "\n" for ref in refs))
        self.answer_pr(sha=self.commit("use"))

    def shared(self):
        folder = self.workspace / "shared"
        return sorted(path.name for path in folder.iterdir()) if folder.exists() else []

    def assert_reviewed(self, done):
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("head-sha", self.outputs())
        self.assertNotIn("::error::", done.stdout)

    def test_writes_the_shared_files_at_a_sha(self):
        sha = self.share({".github/workflows/a.yaml": "jobs: {}\n", "scripts/a.py": "pass\n"})
        self.use(f"{sha} # v1.0.0")
        done = self.prepare()
        self.assert_reviewed(done)
        self.assertEqual(self.shared(), [sha])
        files = self.workspace / "shared" / sha
        self.assertEqual((files / ".github" / "workflows" / "a.yaml").read_text(), "jobs: {}\n")
        self.assertEqual((files / "scripts" / "a.py").read_text(), "pass\n")
        self.assertNotIn("::warning::", done.stdout)
        self.assertFalse((self.workspace / "missing.txt").exists())
        self.assertEqual(list(self.workspace.rglob(".git")), [])

    def test_writes_the_shared_files_of_a_preset_tag(self):
        self.share({"renovate/default.json": "{}\n"}, "v1.2.3")
        self.share({"renovate/default.json": "later\n"})
        self.use("v1.2.3", name="renovate.json", form='"github>windsorcli/.github//renovate/default#{}",')
        self.assert_reviewed(self.prepare())
        self.assertEqual((self.workspace / "shared" / "v1.2.3" / "renovate" / "default.json").read_text(), "{}\n")

    def test_refuses_a_shared_ref_that_is_not_a_sha_or_a_tag(self):
        sha = self.share({"a.txt": "a\n"}, "v1")
        self.git("branch", "v1.0-fix", repo=self.root / "windsorcli" / ".github.git")
        refs = ["main", "v1.0-fix", sha[:12], sha.upper(), "--upload-pack=x", "v1/../../../x", "../x", "v1:refs/heads/x"]
        for ref in refs:
            with self.subTest(ref):
                shutil.rmtree(self.workspace, ignore_errors=True)
                self.use(ref)
                done = self.prepare()
                self.assert_reviewed(done)
                self.assertEqual(self.shared(), [])
                self.assertIn("::warning::The review cannot see `windsorcli/.github` at", done.stdout)

    def test_reads_no_other_repository(self):
        sha = self.share({"a.txt": "a\n"}, "v1")
        lines = [
            f"uses: other/.github/.github/workflows/a.yaml@{sha}",
            f"uses: windsorcli/.github-other/a.yaml@{sha}",
            f"uses: evilwindsorcli/.github/.github/workflows/a.yaml@{sha}",
            f"uses: evil-windsorcli/.github/.github/workflows/a.yaml@{sha}",
            'extends: "github>other/.github#v1"',
            'extends: "github>windsorcli/.github-other#v1"',
        ]
        self.use(*lines, form="{}")
        self.write("notes.md", f"uses: windsorcli/.github/.github/workflows/a.yaml@{sha}\n")
        self.answer_pr(sha=self.commit("notes"))
        done = self.prepare()
        self.assert_reviewed(done)
        self.assertEqual(self.shared(), [])
        self.assertNotIn("::warning::", done.stdout)

    def test_limits_the_number_of_shared_refs_and_takes_the_added_ones_first(self):
        tags = [f"v{n}" for n in range(1, 7)]
        self.share({"a.txt": "a\n"}, *tags)
        self.git("checkout", "--quiet", "main")
        self.use(*tags[:5])
        self.git("checkout", "--quiet", "-B", "change")
        self.use(*tags)
        done = self.prepare()
        self.assert_reviewed(done)
        self.assertEqual(self.shared(), ["v1", "v2", "v3", "v6"])
        self.assertIn("at `v4`, `v5`: a review gets at most 4 refs", done.stdout)

    def test_limits_the_size_of_the_shared_files(self):
        self.share({"a.txt": "a\n"}, "v1")
        self.share({"b.txt": "b" * 5_000_000}, "v2")
        self.use("v2", "v1")
        done = self.prepare()
        self.assert_reviewed(done)
        self.assertEqual(self.shared(), ["v1"])
        self.assertIn("at `v2`: the files are over the size limit", done.stdout)

    def test_reviews_without_shared_files_that_git_cannot_fetch(self):
        self.use("a" * 40)
        for reason in ("Git could not fetch the repository", "no branch or tag of the repository has it"):
            with self.subTest(reason):
                shutil.rmtree(self.workspace, ignore_errors=True)
                done = self.prepare()
                self.assert_reviewed(done)
                self.assertEqual(self.shared(), [])
                text = f"The review cannot see `windsorcli/.github` at `{'a' * 40}`: {reason}."
                self.assertIn(f"::warning::{text}", done.stdout)
                self.assertEqual((self.workspace / "missing.txt").read_text(), f"{text}\n")
            self.share({"a.txt": "a\n"})

    def test_refuses_a_shared_commit_that_no_branch_or_tag_has(self):
        self.share({"a.txt": "a\n"}, "v1")
        shared = self.root / "windsorcli" / ".github.git"
        self.git("config", "uploadpack.allowAnySHA1InWant", "true", repo=shared)
        fork = self.git("commit-tree", "HEAD^{tree}", "-m", "fork", repo=shared)
        self.git("update-ref", "refs/pull/1/head", fork, repo=shared)
        self.use("v1", fork)
        done = self.prepare()
        self.assert_reviewed(done)
        self.assertEqual(self.shared(), ["v1"])
        self.assertIn(f"at `{fork}`: no branch or tag of the repository has it", done.stdout)

    def test_ignores_the_git_attributes_of_the_shared_files(self):
        self.share({"a.txt": "$Id$\n"})
        sha = self.share({".gitattributes": "*.txt ident text eol=crlf\n"})
        self.use(sha)
        self.assert_reviewed(self.prepare())
        self.assertEqual((self.workspace / "shared" / sha / "a.txt").read_bytes(), b"$Id$\n")

    def test_writes_no_markdown_of_a_refused_ref(self):
        self.use("`<b>x</b>]\u0007(y)")
        self.assert_reviewed(self.prepare())
        self.assertIn("at `??b?x?/b????y?`: a ref must be", (self.workspace / "missing.txt").read_text())

    def test_keeps_the_shared_files_in_their_folder(self):
        self.share({"a.txt": "a\n"})
        shared = self.root / "windsorcli" / ".github.git"
        os.symlink("/etc/passwd", shared / "link")
        self.share({}, "v1")
        blob = self.git("rev-parse", "HEAD:a.txt", repo=shared)
        inner = self.git("mktree", repo=shared, input=f"100644 blob {blob}\tescaped.txt\n")
        tree = self.git("mktree", repo=shared, input=f"040000 tree {inner}\t..\n")
        self.git("tag", "v2", self.git("commit-tree", tree, "-m", "escape", repo=shared), repo=shared)
        self.use("v1", "v2")
        done = self.prepare()
        self.assert_reviewed(done)
        self.assertEqual(self.shared(), ["v1"])
        link = self.workspace / "shared" / "v1" / "link"
        self.assertFalse(link.is_symlink())
        self.assertEqual(link.read_text(), "/etc/passwd")
        self.assertIn("at `v2`: Git could not write the files", done.stdout)
        self.assertEqual(list(self.root.rglob("escaped.txt")), [])

    def test_a_push_gets_no_shared_files(self):
        self.use(self.share({"a.txt": "a\n"}))
        self.answers["POST threads None"] = thread_page([thread(1)])
        self.assertEqual(self.prepare("--push").returncode, 0)
        self.assertEqual(self.shared(), [])


if __name__ == "__main__":
    unittest.main()
