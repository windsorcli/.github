#!/usr/bin/env python3
"""Resolves the review threads that model.py names. No model runs in this job.

Only an open thread of the review bot with no answer from a person resolves, so a
wrong ID in the file changes nothing.

Env: GH_TOKEN, GH_REPO, PR_NUMBER.
"""

import json
import os
import sys
from pathlib import Path

from github import RESOLVE, GitHubError, bot_threads, fail, graphql, open_threads, pr_number


def resolve(ids):
    allowed = {thread["id"] for thread in open_threads(bot_threads(os.environ["GH_REPO"], pr_number()))}
    failed = 0
    for thread in ids:
        if thread not in allowed:
            print("Skipped a thread that is not open, or that has an answer.")
            continue
        try:
            graphql(RESOLVE, id=thread)
            print(f"Resolved {thread}.")
        except GitHubError as error:
            print(f"{thread}: {error}", file=sys.stderr)
            failed += 1
    if failed:
        fail(f"GitHub did not resolve {failed} threads.")


if __name__ == "__main__":
    try:
        resolve(json.loads(Path(sys.argv[1]).read_text()))
    except GitHubError as error:
        fail(error)
