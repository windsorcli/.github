#!/usr/bin/env python3
"""Replaces the summary in the PR body after a push. No model runs in this job.

It changes only the block of a completed review, and keeps the issues and the reviewed
commit in it. A block of an older version can have lists of findings. They go into the
job summary, except a list that can have security faults in a public repository. It
writes nothing when the body has a summary of the same commit or of a newer one.

Env: GH_TOKEN, GH_REPO, PR_NUMBER, HEAD_SHA, GITHUB_EVENT_PATH, GITHUB_STEP_SUMMARY.
"""

import json
import os
import sys
from pathlib import Path

from github import GitHubError, fail, gh, is_private_repo, pr_number, write_job_summary
from summary import find, is_newer, old_findings, read, render
from text import MAX_ROW, clean


def refresh(callout):
    path, commit = f"repos/{os.environ['GH_REPO']}/pulls/{pr_number()}", os.environ["HEAD_SHA"]
    pr = gh(path)
    shown = read(pr["body"])
    if not shown:
        print("The PR body has no summary of a completed review, so it stays as it is.")
        return
    if commit == shown["summarized"] or not is_newer(commit, shown["summarized"], pr["head"]):
        print("The PR body has a summary of this commit or of a newer commit, so it stays as it is.")
        return
    for title, rows in old_findings(shown, is_private_repo()).items():
        write_job_summary(clean(title, MAX_ROW), *(f"- {clean(row, MAX_ROW)}" for row in rows))
    block = render(callout, shown["reviewed"], commit, shown["issues"])
    old = find(pr["body"])
    gh(path, "PATCH", {"body": pr["body"][: old.start()] + block + pr["body"][old.end() :]})
    print("Wrote the new summary into the PR body.")


if __name__ == "__main__":
    try:
        refresh(json.loads(Path(sys.argv[1]).read_text())["summary"])
    except GitHubError as error:
        fail(f"The PR body keeps its old summary. {error}")
