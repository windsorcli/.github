"""The summary block in the PR body, and the order of the commits that it names.

The block has the callout of the model, one line with the issues of older bugs, and a
hidden comment with two commits: the one that the last review read, and the one that the
callout describes. A refresh after a push changes the callout and the second commit:

    > [!NOTE] ...

    Issues for older bugs: #12, #30 (closed)

    <!-- claude-code-review:state reviewed=<commit> summarized=<commit> -->

The text of a finding is never in the block, because a finding is a review comment, an
issue, or a row in the job summary. The author of the PR can edit the block, so read()
takes only commits and issue numbers from it, next to the callout.

An older version wrote the commits as visible text, and the findings as lists. read()
also reads that block, and render() writes it in the new form.
"""

import re

from github import GitHubError, pushes

START = "<!-- claude-code-review:summary -->"
END = "<!-- /claude-code-review:summary -->"
ISSUES = "Issues for older bugs: "
# These three are only in a block of an older version.
NEWER = "The PR has newer commits. Comment `/review` to review them."
OLDER = "Faults that were there before this PR"
NOTICE = (
    "Security faults that are older than this PR are not listed. To report a weakness, follow the "
    "`SECURITY.md` of this repository."
)

SHA = "[0-9a-f]{40,64}"
BLOCK = re.compile(rf"{START}[ \t]*\r?\n(?:(?!{START}).)*?{END}", re.DOTALL)
CALLOUT = rf"{START}\n\n(?P<callout>> \[!NOTE\]\n(?:>[^\n]*\n)+)\n"
REVIEWED = re.compile(
    rf"{CALLOUT}(?P<text>.*?)"
    rf"<!-- claude-code-review:state reviewed=(?P<reviewed>{SHA}) summarized=(?P<summarized>{SHA}) -->\n\n{END}",
    re.DOTALL,
)
REVIEWED_BEFORE = re.compile(
    rf"{CALLOUT}(?:From the review of commit {SHA}:\n\n)?(?P<text>.*?)\n*"
    rf"Reviewed commit (?P<reviewed>{SHA})\.(?:\n\nSummary of commit (?P<summarized>{SHA})\.)?\n\n{END}",
    re.DOTALL,
)
LINE = re.compile(rf"^{ISSUES}(#[0-9]{{1,9}}(?: \(closed\))?(?:, #[0-9]{{1,9}}(?: \(closed\))?)*)$", re.MULTILINE)
NUMBER = re.compile(r"#([0-9]+)( \(closed\))?")
LINKED_ROW = re.compile(r"^- \[#([0-9]{1,9})\]\([^)\s]*/issues/\1\)( \(closed\))?: .*\n?", re.MULTILINE)


def find(body):
    """Returns the match of the last block. The author can quote a marker in the text before it."""
    matches = list(BLOCK.finditer(body or ""))
    return matches[-1] if matches else None


def new_body(body, block):
    """Puts the block at the end of the body, in place of the old one."""
    body = body or ""
    if old := find(body):
        body = body[: old.start()] + body[old.end() :].lstrip()
    rest = body.rstrip()
    return f"{rest}\n\n{block}" if rest else block


def read(body):
    """Returns the parts of the block, or None when it is not from a completed review.

    `issues` has the number and the closed state of each issue. `old_text` and `notice` are
    the lists and notes of a block of an older version, and whether it has the notice.
    """
    block = find(body)
    text = block[0].replace("\r\n", "\n") if block else ""
    if match := REVIEWED.fullmatch(text):
        line = LINE.search(match["text"])
        issues, old_text, notice = NUMBER.findall(line[1]) if line else [], "", False
    elif match := REVIEWED_BEFORE.fullmatch(text):
        paragraphs = match["text"].split("\n\n")
        issues, notice = LINKED_ROW.findall(match["text"]), NOTICE in paragraphs
        old_text = "\n\n".join(text for text in paragraphs if text not in (NEWER, NOTICE)).strip()
    else:
        return None
    return {
        "callout": match["callout"].rstrip(),
        "issues": list(dict.fromkeys((int(number), bool(closed)) for number, closed in issues)),
        "old_text": old_text,
        "notice": notice,
        "reviewed": match["reviewed"],
        "summarized": match["summarized"] or match["reviewed"],
    }


def old_findings(shown, private):
    """Returns the rows of a block of an older version that have no issue, by the title of their list.

    A public block without the notice can list a security fault among the older ones, so
    that list is left out, and nothing says so.
    """
    lists, title = {}, "Findings of an earlier review"
    for line in shown["old_text"].split("\n"):
        if match := re.fullmatch(r"\*\*(.+)\*\*", line):
            title = match[1]
        elif line.startswith("- ") and not LINKED_ROW.fullmatch(line):
            if private or shown["notice"] or title != OLDER:
                lists.setdefault(title, []).append(line[2:])
    return lists


def wrap(text, state=""):
    """Returns a block. A comment in the text could end it early or look like the state, so the text gets none."""
    text = text.replace("<!--", "<!\u200b--")
    return "\n\n".join(part for part in (START, text, state, END) if part)


def render(callout, reviewed, summarized, issues=()):
    """Returns the block of a completed review. `issues` has the number and the closed state of each issue."""
    links = ", ".join(f"#{number}{' (closed)' if closed else ''}" for number, closed in issues)
    state = f"<!-- claude-code-review:state reviewed={reviewed} summarized={summarized} -->"
    return wrap(f"{callout}\n\n{ISSUES}{links}" if links else callout, state)


def is_newer(commit, other, head):
    """Says whether the PR branch got `commit` after `other`, or both are the same commit.

    `head` is the head object of the PR. The order is that of the pushes, because a
    force push leaves no ancestry between two commits. Raises GitHubError when GitHub
    does not show the push of `commit`.
    """
    if commit == other:
        return True
    if head["sha"] in (commit, other):
        return head["sha"] == commit
    order = [push["after"] for push in pushes(head, 100)]
    if commit not in order:
        raise GitHubError(f"GitHub does not show when {commit} was pushed.")
    return other not in order[: order.index(commit)]
