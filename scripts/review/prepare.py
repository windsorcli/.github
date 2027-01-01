#!/usr/bin/env python3
"""Writes a PR to a workspace directory, as data for the model.

The workspace gets these files. Nothing in it is run, and it has no .git.

  diff.patch    the diffstat and the patch against the merge base
  head/         the files at the PR head
  rules/        CLAUDE.md and REVIEW.md of the base branch, when they exist
  threads.json  the bot threads that are open or have an answer

A symlink in the PR becomes a file that holds the link target. The diff and the
files use the Git attributes of the base branch.

Sets the outputs pr-number, head-sha, and open-threads. With --push, threads.json
has only the open threads, and the output refresh is "true" when the PR body has
the summary of a completed review for another commit. It then stops before the
fetch when no bot thread is open and refresh is "false".

Env: GH_TOKEN, GH_REPO, PR_NUMBER. ALLOW_FORKS is "true" to accept a PR from a
fork. With COMMENTED_AT, the last push to the PR branch must be older than that
time.
"""

import argparse
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

from github import GitHubError, bot_threads, fail, gh, open_threads, pr_number, pushes, set_output
from summary import read

RULES = ("CLAUDE.md", "REVIEW.md")


def check_push_time(pr, commented_at):
    """Stops when the PR head was pushed after the comment that asks for the review."""
    head = pr["head"]
    last = pushes(head, 1)
    if not last or last[0]["after"] != head["sha"]:
        fail(f"GitHub does not show when {head['sha']} was pushed. Comment /review again in a minute.")
    if datetime.fromisoformat(last[0]["timestamp"]) > datetime.fromisoformat(commented_at):
        fail(f"{head['sha']} was pushed after the /review comment. Comment /review again to review it.")


def write_files(remote, base_ref, head_sha, workspace):
    """Fetches the PR into a temporary repository and writes the workspace files."""
    head = workspace / "head"
    head.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as directory:
        env = dict(
            os.environ,
            GIT_DIR=f"{directory}/git",
            GIT_WORK_TREE=str(head),
            GIT_INDEX_FILE=f"{directory}/index",
            GIT_LFS_SKIP_SMUDGE="1",
            GIT_TERMINAL_PROMPT="0",
        )

        def git(*arguments, **options):
            return subprocess.run(["git", *arguments], env=env, check=True, **options)

        git("init", "--quiet")
        # A private repository needs the token to fetch. The helper reads it from
        # GH_TOKEN, and Git stores nothing.
        git(
            *("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"),
            *("fetch", "--quiet", "--no-tags", remote),
            *(f"+refs/heads/{base_ref}:refs/review/base", f"+{head_sha}:refs/review/head"),
        )
        attributes = "--attr-source=refs/review/base"
        with open(workspace / "diff.patch", "wb") as patch:
            git(
                *(attributes, "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff"),
                *("--no-textconv", "--stat", "--patch", "refs/review/base...refs/review/head"),
                stdout=patch,
            )
        git("read-tree", "refs/review/head")
        git(attributes, "-c", "core.symlinks=false", "checkout-index", "--all")

        (workspace / "rules").mkdir()
        for name in RULES:
            request = f"refs/review/base:{name}\n".encode()
            answer = git("cat-file", "--batch", "--follow-symlinks", input=request, capture_output=True).stdout
            header, _, content = answer.partition(b"\n")
            if header.split()[1:2] == [b"blob"]:
                (workspace / "rules" / name).write_bytes(content[: int(header.split()[2])])


def prepare(workspace, push=False):
    repo, number = os.environ["GH_REPO"], pr_number()
    threads = bot_threads(repo, number)
    still_open = open_threads(threads)
    set_output("pr-number", number)
    set_output("open-threads", len(still_open))
    pr = gh(f"repos/{repo}/pulls/{number}")
    head_repo = (pr["head"]["repo"] or {}).get("full_name")
    if head_repo != repo and (os.environ.get("ALLOW_FORKS") != "true" or not head_repo):
        fail(f"PR {number} is from a fork, and this repository does not review a PR from a fork.")
    head_sha = pr["head"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40,64}", head_sha):
        fail("GitHub returned no valid head commit.")
    if os.environ.get("COMMENTED_AT"):
        check_push_time(pr, os.environ["COMMENTED_AT"])

    if push:
        shown = read(pr["body"])
        refresh = bool(shown) and shown["summarized"] != head_sha
        set_output("refresh", "true" if refresh else "false")
        if not still_open and not refresh:
            print("No bot thread is open, and the PR body has no summary to refresh.")
            return

    remote = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}.git"
    write_files(remote, pr["base"]["ref"], head_sha, workspace)
    relevant = still_open if push else [t for t in threads if not t["resolved"] or t["answered"]]
    (workspace / "threads.json").write_text(json.dumps(relevant, indent=2))
    set_output("head-sha", head_sha)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--push", action="store_true")
    arguments = parser.parse_args()
    try:
        prepare(arguments.workspace.resolve(), arguments.push)
    except GitHubError as error:
        fail(error)
