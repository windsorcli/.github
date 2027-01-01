#!/usr/bin/env python3
"""Posts the result of model.py on the PR. No model runs in this job.

The summary goes into the PR body, between two markers, and replaces the summary
of the last review. Important findings and at most three nits become review
comments. The summary lists the pre-existing faults, and the findings on a line
that the diff does not show, because GitHub rejects a comment there.

Fails when the review did not complete, or when GitHub rejects the PR body or the
comments. The job summary then has what GitHub rejected.

Env: GH_TOKEN, GH_REPO, PR_NUMBER, HEAD_SHA, RUN_URL, GITHUB_STEP_SUMMARY.
"""

import json
import os
import re
import sys
from pathlib import Path

from findings import checked
from github import FINDING, GitHubError, annotate, bot_threads, fail, gh, pr_number

START = "<!-- claude-code-review:summary -->"
END = "<!-- /claude-code-review:summary -->"
MAX_NITS = 3
MAX_BODY = 65536


def load(path):
    """Reads the result, and treats a missing or malformed one as not completed."""
    incomplete = {"complete": False, "reason": "The review job wrote no result.", "summary": "", "findings": []}
    try:
        data = json.loads(path.read_text())
        result = {
            "complete": data["complete"] is True,
            "reason": str(data["reason"]),
            "summary": str(data["summary"]),
            "findings": checked(data["findings"]),
        }
    except (OSError, ValueError, KeyError, TypeError):
        return incomplete
    return result


def select(findings):
    """Splits the findings into comments and two lists for the summary. Drops the nits over the limit."""
    nits = [finding for finding in findings if finding["severity"] == "nit"]
    dropped = {id(finding) for finding in nits[MAX_NITS:]}
    if dropped:
        print(f"Left out {len(dropped)} nits over the limit of {MAX_NITS}.")
    posted = [f for f in findings if f["severity"] != "pre_existing" and id(f) not in dropped]
    comments = [finding for finding in posted if finding["in_diff"]]
    elsewhere = [finding for finding in posted if not finding["in_diff"]]
    return comments, elsewhere, [finding for finding in findings if finding["severity"] == "pre_existing"]


def comment_body(finding):
    label = {"important": "Important", "nit": "Nit"}[finding["severity"]]
    body = f"**{label}:** {finding['summary'].strip()}"
    if finding["failure_scenario"].strip():
        body += f"\n\n**How it fails:** {finding['failure_scenario'].strip()}"
    return f"{body}\n\n{FINDING}"


def list_items(title, findings):
    if not findings:
        return ""
    rows = []
    for finding in findings:
        place = finding["file"] + (f":{finding['line']}" if finding["line"] else "")
        rows.append(f"- `{place.replace('`', '')}`: {' '.join(finding['summary'].split())}")
    return f"\n\n**{title}**\n\n" + "\n".join(rows)


def summary_block(result, elsewhere, existing, head_sha, run_url, note=""):
    if result["complete"]:
        text = result["summary"]
        footer = f"\n\nReviewed commit {head_sha}."
    else:
        text = "\n>\n".join(["> [!WARNING]", "> **Review did not complete**", f"> {' '.join(result['reason'].split())}"])
        footer = f"\n\nSee the [run]({run_url}). Comment `/review` to start it again."
    text += list_items("Findings on lines outside the diff", elsewhere)
    text += list_items("Faults that were there before this PR", existing)
    text += note
    # A marker in the text would end the block early at the next review.
    text = text.replace("<!--", "<!\u200b--")
    return f"{START}\n\n{text}{footer}\n\n{END}\n"


def new_body(body, block):
    pattern = re.escape(START) + r".*?" + re.escape(END) + r"\s*"
    rest = re.sub(pattern, "", body or "", flags=re.DOTALL).rstrip()
    return f"{rest}\n\n{block}" if rest else block


def publish(result):
    repo, number, head_sha = os.environ["GH_REPO"], pr_number(), os.environ["HEAD_SHA"]
    comments, elsewhere, existing = select(result["findings"])

    run_url, accepted = os.environ["RUN_URL"], True

    # A failed read stops the job here, so it cannot replace the author's text.
    current = gh(f"repos/{repo}/pulls/{number}")["body"]
    body = new_body(current, summary_block(result, elsewhere, existing, head_sha, run_url))
    if len(body) > MAX_BODY:
        write_job_summary("Findings that did not fit in the PR body", elsewhere + existing)
        note = f"\n\nThe [run]({run_url}) has {len(elsewhere + existing)} more findings that did not fit here."
        body = new_body(current, summary_block(result, [], [], head_sha, run_url, note))
    try:
        gh(f"repos/{repo}/pulls/{number}", "PATCH", {"body": body})
        print("Wrote the summary into the PR body.")
    except GitHubError as error:
        write_job_summary("Findings of the summary that GitHub did not accept", elsewhere + existing)
        annotate(f"GitHub rejected the PR body with the summary. {error}")
        accepted = False

    # A second run of this job finds its own comments.
    known = {(thread["path"], thread["body"]) for thread in bot_threads(repo, number)} if comments else set()
    payload = [
        {"path": f["file"], "line": f["line"], "side": "RIGHT", "body": comment_body(f)}
        for f in comments
        if (f["file"], comment_body(f)) not in known
    ]
    if payload:
        review = {"commit_id": head_sha, "event": "COMMENT", "comments": payload}
        try:
            gh(f"repos/{repo}/pulls/{number}/reviews", "POST", review)
            print(f"Posted {len(payload)} comments.")
        except GitHubError as error:
            write_job_summary("Findings that GitHub did not accept", comments)
            annotate(f"GitHub rejected the comments. The job summary has them. {error}")
            accepted = False
    if not result["complete"]:
        annotate(f"The review did not complete. {result['reason']}")
    return result["complete"] and accepted


def write_job_summary(title, findings):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as file:
        file.write(list_items(title, findings).lstrip() + "\n")


if __name__ == "__main__":
    try:
        sys.exit(0 if publish(load(Path(sys.argv[1]))) else 1)
    except GitHubError as error:
        fail(error)
