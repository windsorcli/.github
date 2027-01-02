#!/usr/bin/env python3
"""Files the older bugs that bugs.py found as issues. No model runs in this job.

It files at most three issues for one commit, and replaces the text of each bug in the PR body with a
link to its issue. A bug with no issue keeps its text there. It writes nothing when the
PR body does not have the review of HEAD_SHA, because a newer review files its own bugs.

The text of a bug comes from a model that read the code of a PR. clean() makes it one
line of limited length in which GitHub finds no mention, link, reference, or HTML. The
script prints no text of a bug.

Each issue has a hidden marker with two hashes. The first is of the PR and the commit, and
the limit of three counts the issues that have it. The second is of the place and the summary
of the finding, so a second run of this job links the issue that the first run filed. In a
later review, the model of bugs.py finds that issue.

Fails when GitHub rejects an issue or the PR body.

Env: GH_TOKEN, GH_REPO, PR_NUMBER, HEAD_SHA, GITHUB_SERVER_URL.
"""

import hashlib
import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from urllib.parse import quote

from github import GitHubError, annotate, fail, gh, pr_number
from publish import list_items
from summary import find, read

MAX_ISSUES = 3
MAX_TITLE = 120
MAX_TEXT = 800
AUTHOR = "github-actions[bot]"
REVIEW_MARK = "<!-- claude-code-review:bug {} "
BREAK = "\u200b"
# The start of a mention, a reference, an HTML tag or entity, a link, and a bare URL.
ACTIVE = re.compile(r"@|#(?=\d)|\bGH-(?=\d)|<|&(?=[#\w])|\](?=\\*[(\[:])|:(?=\\*/)|\bwww(?=\\*\.)", re.IGNORECASE)
# GitHub links a commit SHA of 7 characters or more. A word of digits only stays whole,
# because it is almost always a number that a person copies.
COMMIT = re.compile(r"(?<![0-9A-Za-z])(?![0-9]+(?![0-9A-Za-z]))[0-9A-Fa-f]{7,40}(?![0-9A-Za-z])")


def clean(text, limit):
    """Returns the text as one line in which nothing is active on GitHub.

    The break after an active character has no width, so a person reads the same text. GitHub
    makes nothing active in a code span, so a command there stays ready to copy. That holds only
    when each backtick stands alone and has no backslash before it. A comment always gets the
    break, because the scripts look for markers in code spans too.
    """
    text = " ".join(text.split())
    text = "".join(character for character in text if not unicodedata.category(character).startswith("C"))
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    parts = [text] if re.search(r"``|\\`", text) else re.split(r"(`[^`]+`)", text)
    parts[::2] = [ACTIVE.sub(lambda match: match[0] + BREAK, part) for part in parts[::2]]
    parts[::2] = [COMMIT.sub(lambda match: BREAK.join(re.findall(".{1,6}", match[0])), part) for part in parts[::2]]
    return "".join(parts).replace("<!--", f"<!{BREAK}--")


def bug_branch(pr, repo):
    """Returns the branch that has the older bugs of a PR, or None when the PR files no issue.

    The author of a fork chooses the text that the model reads. A base that is neither the
    default branch nor a release branch is a part of other work, and its bugs can be new.
    """
    if (pr["head"]["repo"] or {}).get("full_name") != repo:
        print("The PR is from a fork, so it files no issue.")
        return None
    branch = pr["base"]["ref"]
    if branch != pr["base"]["repo"]["default_branch"] and not branch.startswith("release/"):
        print("The PR is not against the default branch or a release branch, so it files no issue.")
        return None
    return branch


def load(path):
    """Reads the result of bugs.py, or raises ValueError."""
    kinds = {"file": str, "line": int, "summary": str, "title": str, "trigger": str, "result": str}
    bugs = json.loads(path.read_text())["bugs"]
    for bug in bugs:
        if any(type(bug[field]) is not kind for field, kind in kinds.items()):
            raise ValueError("a bug has a field of the wrong type")
        if (bug["issue"] is not None and type(bug["issue"]) is not int) or type(bug["closed"]) is not bool:
            raise ValueError("the issue of a bug is not valid")
    return bugs


def digest(*parts):
    return hashlib.sha256("\n".join(map(str, parts)).encode()).hexdigest()[:32]


def review_mark(number, sha):
    """Returns the start of the marker, which all issues of one commit of a PR have."""
    return REVIEW_MARK.format(digest(number, sha))


def marker(number, sha, bug):
    return f"{review_mark(number, sha)}{digest(bug['file'], bug['line'], bug['summary'])} -->"


def filed_before(repo, number, sha, bugs):
    """Reads the issues that earlier runs of this job filed for the commit.

    Returns their count, and the number and the closed state of the issue of each bug
    that has one, by its marker.
    """
    issues = gh(f"repos/{repo}/issues?creator={quote(AUTHOR)}&state=all&per_page=100")
    start = review_mark(number, sha)
    filed = [issue for issue in issues if issue["user"]["login"] == AUTHOR and start in (issue["body"] or "")]
    found = {}
    for mark in (marker(number, sha, bug) for bug in bugs):
        for issue in filed:
            if mark in issue["body"]:
                found[mark] = (issue["number"], issue["state"] == "closed")
    return len(filed), found


def place(bug):
    return f"`{bug['file'].replace('`', '')}:{bug['line']}`"


def issue_for(bug, branch, number, mark):
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GH_REPO']}"
    sha = os.environ["HEAD_SHA"]
    paragraphs = (
        f"The Claude review of #{number} found this bug in code that is older than the PR. Nobody has confirmed it yet.",
        f"**Where:** [{place(bug)}]({url}/blob/{sha}/{quote(bug['file'])}#L{bug['line']}) at commit {sha}",
        f"**Branch:** `{branch}`",
        f"**Trigger:** {clean(bug['trigger'], MAX_TEXT)}",
        f"**Wrong result:** {clean(bug['result'], MAX_TEXT)}",
        mark,
    )
    return {"title": clean(bug["title"], MAX_TITLE), "body": "\n\n".join(paragraphs), "labels": ["bug"]}


def old_row(bug):
    """Returns the row that publish.py wrote for the bug."""
    row = list_items("", [bug | {"severity": "pre_existing", "failure_scenario": ""}]).rsplit("\n", 1)[-1]
    return row.replace("<!--", "<!\u200b--")


def new_row(bug, issue, closed):
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GH_REPO']}/issues/{issue}"
    state = " (closed)" if closed else ""
    return f"- [#{issue}]({url}){state}: {place(bug)}: {clean(bug['title'], MAX_TITLE)}"


def has_review(pr):
    shown = read(pr["body"])
    if shown and shown["reviewed"] == os.environ["HEAD_SHA"]:
        return True
    print("The PR body does not have this review, so it stays as it is.")
    return False


def link_issues(path, linked):
    """Replaces the rows of the bugs in the PR body. It reads the body again, because a person can edit it."""
    pr = gh(path)
    if not linked or not has_review(pr):
        return
    body, block = pr["body"], find(pr["body"])
    lines = block[0].split("\n")
    for bug, issue, closed in linked:
        rows = [n for n, line in enumerate(lines) if line.rstrip("\r") == old_row(bug)]
        if rows:
            lines[rows[0]] = new_row(bug, issue, closed)
        else:
            annotate(f"The PR body does not have the text of the bug of issue {issue}, so it gets no link.", "warning")
    changed = "\n".join(lines)
    if changed != block[0]:
        gh(path, "PATCH", {"body": body[: block.start()] + changed + body[block.end() :]})
        print("Wrote the links into the PR body.")


def file_issues(bugs):
    repo, number, sha = os.environ["GH_REPO"], pr_number(), os.environ["HEAD_SHA"]
    path = f"repos/{repo}/pulls/{number}"
    pr = gh(path)
    branch = bug_branch(pr, repo)
    if not branch or not has_review(pr):
        return True
    count, before = filed_before(repo, number, sha, bugs)
    # The model can link the issues of an earlier run for this commit, and they still count.
    left, linked, accepted = MAX_ISSUES - count, [], True
    for bug in bugs:
        mark = marker(number, sha, bug)
        issue, closed = (bug["issue"], bug["closed"]) if bug["issue"] else before.get(mark, (None, False))
        if not issue:
            if left <= 0:
                continue
            left -= 1
            try:
                issue = gh(f"repos/{repo}/issues", "POST", issue_for(bug, branch, number, mark))["number"]
                print(f"Filed issue {issue}.")
            except GitHubError as error:
                annotate(f"GitHub did not accept an issue. The PR body keeps the bug. {error}")
                accepted = False
                continue
        linked.append((bug, issue, closed))
    link_issues(path, linked)
    return accepted


if __name__ == "__main__":
    try:
        sys.exit(0 if file_issues(load(Path(sys.argv[1]))) else 1)
    except (GitHubError, OSError, ValueError, KeyError, TypeError) as error:
        detail = error if isinstance(error, GitHubError) else "The result of the comparison is not valid."
        fail(f"The PR body keeps the bugs that have no link. {detail}")
