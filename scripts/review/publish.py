#!/usr/bin/env python3
"""Posts the result of model.py on the PR. No model runs in this job.

The summary goes into the PR body, between two markers, and replaces the summary
of the last review. A summary of a newer commit stays, and the findings of this
review go under it. The body does not change when it has the review of a newer
commit. Important findings and at most three nits become review comments. The
summary lists the pre-existing faults, and the findings on a line that the diff
does not show, because GitHub rejects a comment there. When the model job could
not check for repeats, only the job summary has the findings. The summary also says
what the review did not see or could not check.

Fails when the review did not complete, or when GitHub rejects the PR body or the
comments. The job summary then has what GitHub rejected.

Env: GH_TOKEN, GH_REPO, PR_NUMBER, HEAD_SHA, RUN_URL, GITHUB_STEP_SUMMARY, GITHUB_EVENT_PATH.
"""

import json
import os
import sys
from pathlib import Path

from findings import SEVERITIES, checked
from github import FINDING, GitHubError, annotate, bot_threads, fail, gh, pr_number
from summary import NEWER, OLDER, find, is_newer, notice, read, render, wrap

MAX_NITS = 3
# GitHub accepts 65536 characters. The rest is for a longer summary after a push.
MAX_BODY = 60000


def load(path):
    """Reads the result, and treats a missing or malformed one as not completed."""
    incomplete = {"complete": False, "reason": "The review job wrote no result.", "summary": "", "findings": [], "hold": False}
    incomplete["missing"] = ""
    try:
        data = json.loads(path.read_text())
        result = {
            "complete": data["complete"] is True,
            "reason": str(data["reason"]),
            "summary": str(data["summary"]),
            "findings": checked(data["findings"]),
            "hold": data["hold"] is True,
            "missing": str(data.get("missing") or ""),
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


def list_items(title, findings, scenarios=("important",)):
    if not findings:
        return ""
    rows = []
    for finding in findings:
        place = finding["file"] + (f":{finding['line']}" if finding["line"] else "")
        row = f"- `{place.replace('`', '')}`: {' '.join(finding['summary'].split())}"
        if finding["severity"] in scenarios and finding["failure_scenario"].strip():
            row += f" **How it fails:** {' '.join(finding['failure_scenario'].split())}"
        rows.append(row)
    return f"\n\n**{title}**\n\n" + "\n".join(rows)


def warning(reason, findings, newer, run_url):
    """Returns the block of a review that did not complete. A refresh does not change it."""
    lines = ["> [!WARNING]", "> **Review did not complete**", f"> {' '.join(reason.split())}"]
    link = f"See the [run]({run_url}). Comment `/review` to start it again."
    return wrap("\n>\n".join(lines), findings, notice(), NEWER if newer else "", link)


def new_body(body, block):
    """Puts the block at the end of the body, in place of the old one."""
    body = body or ""
    if old := find(body):
        body = body[: old.start()] + body[old.end() :].lstrip()
    rest = body.rstrip()
    return f"{rest}\n\n{block}" if rest else block


def write_body(path, pr, result, elsewhere, existing, note):
    """Writes the block into the PR body, and returns False when the body does not get it."""
    head_sha, run_url = os.environ["HEAD_SHA"], os.environ["RUN_URL"]
    callout, summarized, shown = result["summary"], head_sha, read(pr["body"])
    if shown:
        try:
            if not is_newer(head_sha, shown["reviewed"], pr["head"]):
                write_job_summary("Findings of a commit that is older than the last review", elsewhere + existing)
                print("The PR body has the review of a newer commit, so it stays as it is.")
                return True
            if not is_newer(head_sha, shown["summarized"], pr["head"]):
                callout, summarized = shown["callout"], shown["summarized"]
        except GitHubError as error:
            write_job_summary("Findings that are not in the PR body", elsewhere + existing)
            annotate(f"The order of the commits is unknown, so the PR body stays as it is. {error}")
            return False

    def body_with(findings):
        if result["complete"]:
            block = render(callout, findings, head_sha, summarized, pr["head"]["sha"])
        else:
            block = warning(result["reason"], findings, pr["head"]["sha"] != head_sha, run_url)
        return new_body(pr["body"], block + "\n")

    lists = list_items("Findings on lines outside the diff", elsewhere)
    lists += list_items(OLDER, existing)
    body = body_with((lists + note).strip())
    if len(body) > MAX_BODY and (elsewhere or existing):
        write_job_summary("Findings that did not fit in the PR body", elsewhere + existing)
        note += f"\n\nThe [run]({run_url}) has {len(elsewhere + existing)} more findings that did not fit here."
        body = body_with(note.strip())
    try:
        gh(path, "PATCH", {"body": body})
    except GitHubError as error:
        write_job_summary("Findings of the summary that GitHub did not accept", elsewhere + existing)
        annotate(f"GitHub rejected the PR body with the summary. {error}")
        return False
    print("Wrote the summary into the PR body.")
    return True


def publish(result):
    repo, number, head_sha = os.environ["GH_REPO"], pr_number(), os.environ["HEAD_SHA"]
    run_url, note = os.environ["RUN_URL"], "".join(f"\n\n{line}" for line in result["missing"].splitlines())
    if result["hold"] and result["findings"]:
        write_job_summary("Findings that can repeat an earlier comment", result["findings"])
        note += f"\n\nThe [run]({run_url}) has {len(result['findings'])} findings that are not posted here."
        result["findings"] = []
    comments, elsewhere, existing = select(result["findings"])

    # A failed read stops the job before the PATCH, so it cannot replace the author's text.
    try:
        pr = gh(f"repos/{repo}/pulls/{number}")
    except GitHubError:
        write_job_summary("Findings that are not posted", result["findings"])
        raise
    accepted = write_body(f"repos/{repo}/pulls/{number}", pr, result, elsewhere, existing, note)
    try:
        post_comments(repo, number, head_sha, comments)
    except GitHubError as error:
        write_job_summary("Findings that are not posted", comments)
        annotate(f"The comments are not posted. The job summary has them. {error}")
        accepted = False
    if not result["complete"]:
        annotate(f"The review did not complete. {result['reason']}")
    return result["complete"] and accepted


def post_comments(repo, number, head_sha, findings):
    """Posts the findings, without those that an earlier run of this job posted."""
    if not findings:
        return
    known = {(thread["path"], thread["body"]) for thread in bot_threads(repo, number)}
    comments = [
        {"path": f["file"], "line": f["line"], "side": "RIGHT", "body": comment_body(f)}
        for f in findings
        if (f["file"], comment_body(f)) not in known
    ]
    if comments:
        review = {"commit_id": head_sha, "event": "COMMENT", "comments": comments}
        gh(f"repos/{repo}/pulls/{number}/reviews", "POST", review)
    print(f"Posted {len(comments)} comments.")


def write_job_summary(title, findings):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as file:
        file.write(list_items(title, findings, SEVERITIES).lstrip() + "\n")


if __name__ == "__main__":
    try:
        sys.exit(0 if publish(load(Path(sys.argv[1]))) else 1)
    except GitHubError as error:
        fail(error)
