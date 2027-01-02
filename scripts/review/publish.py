#!/usr/bin/env python3
"""Posts the result of model.py on the PR. No model runs in this job.

The PR body gets the summary, between two markers, in place of the summary of the last
review. A summary of a newer commit stays, and the body does not change when it has the
review of a newer commit. When the review did not complete, the body gets a warning.

Each finding that the PR causes is a review comment: all important ones, and at most
three nits. It is on its line when the diff shows that line. If not, it is a comment on a
file that the PR changes, because GitHub accepts no other place, and its text names the
file and the line.

The body never has the text of a finding. The job summary gets the bugs that are older
than the PR, because issues.py files at most three of them, and runs only in some
repositories. It also gets the findings that are not posted, with the reason, and the
shared files that the review did not see.

Fails when the review did not complete, or when GitHub rejects the PR body or a comment.

Env: GH_TOKEN, GH_REPO, PR_NUMBER, HEAD_SHA, RUN_URL, GITHUB_STEP_SUMMARY.
"""

import json
import os
import sys
from pathlib import Path

from findings import checked
from github import FINDING, GitHubError, annotate, bot_threads, fail, gh, pr_number, write_job_summary
from summary import OLDER, find, is_newer, read, render, wrap
from text import MAX_ROW, clean, place

MAX_NITS = 3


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
    """Splits the findings into the ones to post, the nits over the limit, and the older bugs."""
    older = [finding for finding in findings if finding["severity"] == "pre_existing"]
    nits = [finding for finding in findings if finding["severity"] == "nit"][MAX_NITS:]
    left_out = {id(finding) for finding in older + nits}
    return [finding for finding in findings if id(finding) not in left_out], nits, older


def scenario(finding):
    """Returns the text that says how the fault fails, or an empty string."""
    return f"**How it fails:** {finding['failure_scenario']}" if finding["failure_scenario"].strip() else ""


def comment_body(finding):
    """Returns the text of the comment, which names the place when the comment is not on it."""
    label = {"important": "Important", "nit": "Nit"}[finding["severity"]]
    where = "" if finding["in_diff"] else f"{place(finding)}: "
    parts = (f"**{label}:** {where}{finding['summary']}", scenario(finding))
    return "\n\n".join([clean(part, MAX_ROW) for part in parts if part] + [FINDING])


def report(title, findings):
    """Writes the findings into the job summary."""
    if findings:
        rows = (f"{place(f)}: {f['summary']} {scenario(f)}" for f in findings)
        write_job_summary(title, *(f"- {clean(row, MAX_ROW)}" for row in rows))


def warning(run_url):
    """Returns the block of a review that did not complete. A refresh does not change it."""
    return wrap(f"> [!WARNING]\n> The review did not complete. See the [run]({run_url}), then comment `/review` to start it again.")


def new_body(body, block):
    """Puts the block at the end of the body, in place of the old one."""
    body = body or ""
    if old := find(body):
        body = body[: old.start()] + body[old.end() :].lstrip()
    rest = body.rstrip()
    return f"{rest}\n\n{block}" if rest else block


def write_body(path, pr, result):
    """Writes the block into the PR body, and returns False when the body does not get it."""
    head_sha = os.environ["HEAD_SHA"]
    callout, summarized, shown = result["summary"], head_sha, read(pr["body"])
    if shown:
        try:
            if not is_newer(head_sha, shown["reviewed"], pr["head"]):
                print("The PR body has the review of a newer commit, so it stays as it is.")
                return True
            if not is_newer(head_sha, shown["summarized"], pr["head"]):
                callout, summarized = shown["callout"], shown["summarized"]
        except GitHubError as error:
            annotate(f"The order of the commits is unknown, so the PR body stays as it is. {error}")
            return False
    block = render(callout, head_sha, summarized) if result["complete"] else warning(os.environ["RUN_URL"])
    try:
        gh(path, "PATCH", {"body": new_body(pr["body"], block + "\n")})
    except GitHubError as error:
        annotate(f"GitHub rejected the PR body with the summary. {error}")
        return False
    print("Wrote the summary into the PR body.")
    return True


def publish(result):
    repo, number, head_sha = os.environ["GH_REPO"], pr_number(), os.environ["HEAD_SHA"]
    if not result["complete"]:
        write_job_summary("The review did not complete", clean(result["reason"], MAX_ROW))
    if result["missing"]:
        write_job_summary("Shared files that the review did not see", *(f"- {line}" for line in result["missing"].splitlines()))
    if result["hold"]:
        report("Findings that are not posted, because they can repeat an earlier comment", result["findings"])
        result["findings"] = []
    posted, nits, older = select(result["findings"])
    report(f"Nits over the limit of {MAX_NITS}", nits)
    report(OLDER, older)

    # A failed read stops the job before the PATCH, so it cannot replace the author's text.
    try:
        pr = gh(f"repos/{repo}/pulls/{number}")
    except GitHubError:
        report("Findings that are not posted", posted)
        raise
    accepted = write_body(f"repos/{repo}/pulls/{number}", pr, result)
    try:
        rejected = post_comments(repo, number, head_sha, posted)
    except GitHubError as error:
        rejected = posted
        annotate(error)
    if rejected:
        report("Findings that are not posted", rejected)
        annotate(f"{len(rejected)} findings are not posted. The job summary has them.")
    if not result["complete"]:
        annotate(f"The review did not complete. {result['reason']}")
    return result["complete"] and accepted and not rejected


def post_comments(repo, number, head_sha, findings):
    """Posts the findings, without those that an earlier run of this job posted.

    Returns the findings that GitHub did not accept. A review takes only comments on lines,
    so each comment on a file is its own request.
    """
    if not findings:
        return []
    known = {(thread["path"], thread["body"]) for thread in bot_threads(repo, number)}
    new = [f for f in findings if (f["file"] if f["in_diff"] else f["changed_file"], comment_body(f)) not in known]
    on_line = [finding for finding in new if finding["in_diff"]]
    rejected = []
    if on_line:
        comments = [{"path": f["file"], "line": f["line"], "side": "RIGHT", "body": comment_body(f)} for f in on_line]
        try:
            review = {"commit_id": head_sha, "event": "COMMENT", "comments": comments}
            gh(f"repos/{repo}/pulls/{number}/reviews", "POST", review)
        except GitHubError as error:
            annotate(error)
            rejected += on_line
    for finding in new:
        if finding["in_diff"]:
            continue
        comment = {"commit_id": head_sha, "path": finding["changed_file"], "subject_type": "file"}
        try:
            if not finding["changed_file"]:
                raise GitHubError("The PR has no file for the comment.")
            gh(f"repos/{repo}/pulls/{number}/comments", "POST", comment | {"body": comment_body(finding)})
        except GitHubError as error:
            annotate(error)
            rejected.append(finding)
    print(f"Posted {len(new) - len(rejected)} comments.")
    return rejected


if __name__ == "__main__":
    try:
        sys.exit(0 if publish(load(Path(sys.argv[1]))) else 1)
    except GitHubError as error:
        fail(error)
