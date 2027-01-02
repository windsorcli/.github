#!/usr/bin/env python3
"""Uploads the security faults that are older than the PR as private code scanning alerts.

Only people with write access can read the alerts of a branch. This script runs in the job
of model.py, because an artifact and a job output are public. It has the token that
model.py must not get, and it runs no model.

It uploads in each review, also without a fault, and prints the same text in both cases.
A run, its duration, or a failure thus does not show that the review found something. For
the same reason, an error has no detail: GitHub can repeat the text of a fault in it.

GitHub copies the alerts of a branch to an open PR from that branch, where everybody can
read them. See alert_branch() for the branches that are safe.

Each review has its own category, because an upload closes the older alerts of its category.
A private repository has no code scanning, and the job summary of its review lists the faults.

Env: GH_TOKEN, GH_REPO, PR_NUMBER, HEAD_SHA, GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT,
GITHUB_EVENT_PATH.
"""

import base64
import contextlib
import gzip
import hashlib
import json
import os
import sys
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote

from github import GitHubError, fail, gh, is_private_repo, pr_number

TOOL = "Claude review"
RULE = "older-security-fault"
POLLS = 24
POLL_SECONDS = 5
DONE = "The upload to code scanning is complete. Each review has one, with or without a security fault."
FAILED = (
    "The upload to code scanning failed. Each review has one, so this does not show that the review found a "
    "security fault. Check that the caller gives `security-events: write`, then comment `/review`."
)
NO_BRANCH = (
    "The upload to code scanning did not start, because the default branch has an open PR, and GitHub shows "
    "the alerts of a branch on its PR. Each review has an upload, with or without a security fault."
)


class NoBranch(Exception):
    """Each branch that could get the alerts has an open PR."""


def plain(text):
    """Removes the characters that GitHub can reject, because a rejected upload loses the fault."""
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs"))


def alert_branch(repo, pr):
    """Returns the branch for the alerts: the base if it is a release branch, else the default branch.

    It skips a branch with an open PR, because GitHub would publish the alerts there. A branch
    of other work can get such a PR later, so it is never used.
    """
    base, default = pr["base"]["ref"], pr["base"]["repo"]["default_branch"]
    for branch in dict.fromkeys([base, default] if base.startswith("release/") else [default]):
        head = quote(f"{repo.split('/')[0]}:{branch}", safe="")
        if gh(f"repos/{repo}/pulls?state=open&head={head}&per_page=1") == []:
            return branch
    raise NoBranch


def result(fault, number, head_sha):
    """Returns one fault as a SARIF result.

    The line is that of the PR head, and the base can have the fault on another line, so the
    message names the commit. GitHub merges results with the same fingerprint into one alert,
    and without one it merges all faults on a line.
    """
    file, line = plain(fault["file"]), fault["line"]
    text = plain(fault["summary"]).strip()
    if scenario := plain(fault["failure_scenario"]).strip():
        text += f"\n\nHow it fails: {scenario}"
    if fault["unclear"]:
        text += "\n\nThe check for security faults failed, so this can be an ordinary bug."
    place = f"{file}:{line}" if line else file
    text += f"\n\nFound in the review of PR {number}, at {place} of commit {head_sha}."
    key = json.dumps([file, fault["summary"], fault["failure_scenario"]])
    location = {"artifactLocation": {"uri": quote(file.lstrip("/")) or "unknown"}, "region": {"startLine": line or 1}}
    return {
        "ruleId": RULE,
        "level": "warning",
        "message": {"text": text},
        "locations": [{"physicalLocation": location}],
        "partialFingerprints": {"primaryLocationLineHash": hashlib.sha256(key.encode()).hexdigest()},
    }


def sarif(results, category):
    """Returns the SARIF document of a run."""
    rule = {
        "id": RULE,
        "shortDescription": {"text": "Security fault that is older than the reviewed PR"},
        "fullDescription": {"text": "A model found this fault, and nobody confirmed it."},
        "properties": {"tags": ["security"]},
    }
    run = {
        "tool": {"driver": {"name": TOOL, "rules": [rule]}},
        "automationDetails": {"id": f"{category}/"},
        "results": results,
    }
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0", "runs": [run]}


def upload(faults):
    """Sends the faults, and returns whether GitHub processed them.

    GitHub accepts a file first and can reject its content later, so it waits for the final
    state. A failed read of the state says nothing about the upload, so it reads again.
    """
    repo, number = os.environ["GH_REPO"], pr_number()
    branch = alert_branch(repo, gh(f"repos/{repo}/pulls/{number}"))
    commit = gh(f"repos/{repo}/git/ref/heads/{quote(branch)}")["object"]["sha"]
    category = f"claude-review/{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}-{number}"
    document = sarif([result(fault, number, os.environ["HEAD_SHA"]) for fault in faults], category)
    content = base64.b64encode(gzip.compress(json.dumps(document).encode())).decode()
    payload = {"commit_sha": commit, "ref": f"refs/heads/{branch}", "sarif": content}
    sent = gh(f"repos/{repo}/code-scanning/sarifs", "POST", payload)
    for _ in range(POLLS):
        with contextlib.suppress(GitHubError):
            state = gh(f"repos/{repo}/code-scanning/sarifs/{sent['id']}")["processing_status"]
            if state != "pending":
                return state == "complete"
        time.sleep(POLL_SECONDS)
    return False


def main(path):
    """Hides each exception, because a message or a traceback can have the text of a fault."""
    if is_private_repo():
        print("A private repository has no code scanning, so this step uploads nothing.")
        return
    try:
        uploaded = upload(json.loads(path.read_text()))
    except NoBranch:
        fail(NO_BRANCH)
    except Exception:
        uploaded = False
    if not uploaded:
        fail(FAILED)
    print(DONE)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
