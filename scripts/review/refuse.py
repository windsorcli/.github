#!/usr/bin/env python3
"""Writes a comment on the PR when prepare.py refuses a /review. No model runs in this job.

Env: GH_TOKEN, GH_REPO, PR_NUMBER, REFUSAL.
"""

import os

from github import GitHubError, fail, gh, pr_number

if __name__ == "__main__":
    text = f"> [!WARNING]\n> **Review did not start**\n>\n> {os.environ['REFUSAL']}"
    try:
        gh(f"repos/{os.environ['GH_REPO']}/issues/{pr_number()}/comments", "POST", {"body": text})
    except GitHubError as error:
        fail(error)
