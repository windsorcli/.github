#!/usr/bin/env python3
"""Replaces the summary in the PR body after a push. No model runs in this job.

It changes only the block of a completed review, and keeps the findings of that
review in it. In a public repository, a block without the notice can list security
faults, so it loses its list of the faults that are older than the PR. It writes
nothing when the body has a summary of the same commit or of a newer one.

Env: GH_TOKEN, GH_REPO, PR_NUMBER, HEAD_SHA, GITHUB_EVENT_PATH.
"""

import json
import os
import sys
from pathlib import Path

from github import GitHubError, fail, gh, is_private_repo, pr_number
from summary import find, is_newer, read, render, without_older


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
    findings = shown["findings"]
    if not shown["notice"] and not is_private_repo():
        findings = without_older(findings)
    block = render(callout, findings, shown["reviewed"], commit, pr["head"]["sha"])
    old = find(pr["body"])
    gh(path, "PATCH", {"body": pr["body"][: old.start()] + block + pr["body"][old.end() :]})
    print("Wrote the new summary into the PR body.")


if __name__ == "__main__":
    try:
        refresh(json.loads(Path(sys.argv[1]).read_text())["summary"])
    except GitHubError as error:
        fail(f"The PR body keeps its old summary. {error}")
