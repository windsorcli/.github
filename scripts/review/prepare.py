#!/usr/bin/env python3
"""Writes a PR to a workspace directory, as data for the model.

The workspace gets these files. Nothing in it is run, and it has no .git.

  diff.patch    the diffstat and the patch against the merge base
  head/         the files at the PR head
  shared/REF/   windsorcli/.github at each ref that the workflows, actions, and
                Renovate config in head/ use, for a full review only
  missing.txt   the refs that shared/ does not have, with the reasons, when there
                are any
  rules/        CLAUDE.md and REVIEW.md of the base branch, when they exist
  threads.json  the bot threads that are open or have an answer

A symlink in the PR becomes a file that holds the link target. The diff and the
files use the Git attributes of the base branch.

The PR chooses the refs in shared/, and GitHub serves the commit of a fork under
the name of the main repository. The script thus fetches the branches and the tags
of that repository, and never a ref that the PR names. It accepts only a full SHA or
a version tag that it finds there, and it limits the number of refs and their size.
When it cannot write a ref, it prints a warning and the review runs without those
files.

Sets the outputs pr-number, head-sha, and open-threads. With --push, threads.json
has only the open threads, and the output refresh is "true" when the PR body has
the summary of a completed review for another commit. It then stops before the
fetch when no bot thread is open and refresh is "false". With --summary, no
review runs, so threads.json is empty and shared/ is not written. When the script refuses a
PR, it sets the output refusal to the reason, for refuse.py, and no head-sha.

Env: GH_TOKEN, GH_REPO, PR_NUMBER. ALLOW_FORKS is "true" to accept a PR from a
fork. COMMENTED_AT and COMMENTER are the time and the author of a /review comment.
The last push to the PR branch must be older than the comment, and for a fork the
author must have write access to the repository.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from github import GitHubError, annotate, bot_threads, fail, gh, open_threads, pr_number, pushes, set_output
from summary import read

RULES = ("CLAUDE.md", "REVIEW.md")

SHARED = "windsorcli/.github"
SHARED_USE = re.compile(
    r"""(?<![\w./-])windsorcli/\.github/[^\s"'@]+@([^\s"'#]+)|github>windsorcli/\.github(?:[/:][^\s"'#]*)?\#([^\s"']+)""",
    re.IGNORECASE,
)
SHARED_REF = re.compile(r"[0-9a-f]{40}|v[0-9]{1,5}(\.[0-9]{1,5}){0,2}")
SHARED_FILES = re.compile(
    r"\.github/.*\.(ya?ml|json5?)|(.*/)?action\.ya?ml|renovate\.json5?|\.renovaterc(\.json5?)?", re.DOTALL
)
MAX_SHARED_REFS = 4
MAX_SHARED_BYTES = 5_000_000
SHARED_TIMEOUT = 60
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def refuse(reason):
    """Stops the review, and gives the reason to refuse.py. The reason is one line, with no text of the PR."""
    set_output("refusal", reason)
    fail(reason)


def check_commenter(repo, number, login):
    """Stops when the author of the comment cannot write to the repository. A member of the organization can have no role in it."""
    access = gh(f"repos/{repo}/collaborators/{quote(login, safe='')}/permission")
    if access["permission"] not in ("admin", "write"):
        refuse(f"PR {number} is from a fork. Only a person with write access to this repository can start its review.")


def check_push_time(pr, commented_at):
    """Stops when the PR head was pushed after the comment that asks for the review."""
    head = pr["head"]
    last = pushes(head, 1)
    if not last or last[0]["after"] != head["sha"]:
        refuse(f"GitHub does not show when {head['sha']} was pushed. Comment /review again in a minute.")
    if datetime.fromisoformat(last[0]["timestamp"]) > datetime.fromisoformat(commented_at):
        refuse(f"{head['sha']} was pushed after the /review comment. Comment /review again to review it.")


def git_for(directory, work_tree):
    """Returns a function that runs Git with a repository in `directory`. Git writes its files to `work_tree`."""
    env = dict(
        os.environ,
        GIT_DIR=f"{directory}/git",
        GIT_WORK_TREE=str(work_tree),
        GIT_INDEX_FILE=f"{directory}/index",
        GIT_LFS_SKIP_SMUDGE="1",
        GIT_TERMINAL_PROMPT="0",
    )

    def git(*arguments, **options):
        return subprocess.run(["git", *arguments], env=env, check=True, **options)

    git("init", "--quiet")
    return git


def write_files(remote, base_ref, head_sha, workspace):
    """Fetches the PR into a temporary repository and writes the workspace files."""
    head = workspace / "head"
    head.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as directory:
        git = git_for(directory, head)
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


def shared_refs(workspace):
    """Returns the refs of the shared repository that head/ uses. The refs on added lines come first."""

    def refs(text):
        return dict.fromkeys(a or b for a, b in SHARED_USE.findall(text))

    def read(path):
        return path.read_bytes().decode(errors="replace")

    head = workspace / "head"
    files = sorted(path for path in head.rglob("*") if path.is_file())
    used = refs("\n".join(read(path) for path in files if SHARED_FILES.fullmatch(path.relative_to(head).as_posix())))
    added = refs("\n".join(line for line in read(workspace / "diff.patch").split("\n") if line.startswith("+")))
    return sorted(used, key=lambda ref: ref not in added)


def write_shared_ref(git, ref, target, limit):
    """Writes the files of the shared repository at one ref, and returns their size in bytes."""
    name = f"refs/shared/tags/{ref}" if ref.startswith("v") else ref
    try:
        found = git("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}", capture_output=True, text=True)
    except subprocess.CalledProcessError:
        raise ValueError("no branch or tag of the repository has it")
    commit = found.stdout.strip()
    rows = git("ls-tree", "-r", "-l", "-z", commit, capture_output=True).stdout.split(b"\0")
    size = sum(int(row.split()[3]) for row in rows if row.split()[1:2] == [b"blob"])
    if size > limit:
        raise ValueError("the files are over the size limit")
    target.mkdir(parents=True)
    # Git refuses a path with `..` or `.git`, and writes a symlink as a plain file. The
    # empty tree has no attributes, so Git writes the files as they are in the commit.
    options = (f"--attr-source={EMPTY_TREE}", f"--work-tree={target}", "-c", "core.symlinks=false")
    git("read-tree", commit)
    git(*options, "checkout-index", "--all")
    return size


def write_shared(remote, workspace):
    """Writes the refs of the shared repository that head/ uses, and missing.txt. A failure does not stop the review."""
    missing = []

    def skip(refs, reason):
        names = ", ".join(f"`{re.sub(r'[^A-Za-z0-9_./-]', '?', ref)[:60]}`" for ref in refs[:5])
        missing.append(f"The review cannot see `{SHARED}` at {names}: {reason}.")
        annotate(missing[-1], "warning")

    refs = shared_refs(workspace)
    refused = [ref for ref in refs if not SHARED_REF.fullmatch(ref)]
    accepted = [ref for ref in refs if SHARED_REF.fullmatch(ref)]
    if refused:
        skip(refused, "a ref must be a full SHA or a version tag")
    if accepted[MAX_SHARED_REFS:]:
        skip(accepted[MAX_SHARED_REFS:], f"a review gets at most {MAX_SHARED_REFS} refs")
    accepted, left = accepted[:MAX_SHARED_REFS], MAX_SHARED_BYTES
    if accepted:
        with tempfile.TemporaryDirectory() as directory:
            git = git_for(directory, workspace / "shared")
            own = ("+refs/heads/*:refs/shared/heads/*", "+refs/tags/*:refs/shared/tags/*")
            fetch = ("-c", "credential.helper=", "fetch", "--quiet", "--no-tags", remote, *own)
            try:
                git(*fetch, timeout=SHARED_TIMEOUT)
            except subprocess.SubprocessError:
                skip(accepted, "Git could not fetch the repository")
                accepted = []
            for ref in accepted:
                target = workspace / "shared" / ref
                try:
                    left -= write_shared_ref(git, ref, target, left)
                except (ValueError, OSError, subprocess.SubprocessError) as error:
                    shutil.rmtree(target, ignore_errors=True)
                    skip([ref], error if isinstance(error, ValueError) else "Git could not write the files")
    if missing:
        (workspace / "missing.txt").write_text("\n".join(missing) + "\n")


def prepare(workspace, push=False, summary=False):
    repo, number = os.environ["GH_REPO"], pr_number()
    threads = [] if summary else bot_threads(repo, number)
    still_open = open_threads(threads)
    set_output("pr-number", number)
    if not summary:
        set_output("open-threads", len(still_open))
    pr = gh(f"repos/{repo}/pulls/{number}")
    head_repo = (pr["head"]["repo"] or {}).get("full_name")
    if head_repo != repo and (os.environ.get("ALLOW_FORKS") != "true" or not head_repo):
        refuse(f"PR {number} is from a fork, and this repository does not review a PR from a fork.")
    head_sha = pr["head"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40,64}", head_sha):
        fail("GitHub returned no valid head commit.")
    if os.environ.get("COMMENTED_AT"):
        try:
            if head_repo != repo:
                check_commenter(repo, number, os.environ["COMMENTER"])
            check_push_time(pr, os.environ["COMMENTED_AT"])
        except GitHubError as error:
            annotate(error)
            refuse("GitHub did not answer a check that a /review needs. The run has the error. Comment /review again in a minute.")

    if push:
        shown = read(pr["body"])
        refresh = bool(shown) and shown["summarized"] != head_sha
        set_output("refresh", "true" if refresh else "false")
        if not still_open and not refresh:
            print("No bot thread is open, and the PR body has no summary to refresh.")
            return

    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    write_files(f"{server}/{repo}.git", pr["base"]["ref"], head_sha, workspace)
    if not push and not summary:
        write_shared(f"{server}/{SHARED}.git", workspace)
    relevant = still_open if push else [t for t in threads if not t["resolved"] or t["answered"]]
    (workspace / "threads.json").write_text(json.dumps(relevant, indent=2))
    set_output("head-sha", head_sha)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--push", action="store_true")
    mode.add_argument("--summary", action="store_true")
    arguments = parser.parse_args()
    try:
        prepare(arguments.workspace.resolve(), arguments.push, arguments.summary)
    except GitHubError as error:
        fail(error)
