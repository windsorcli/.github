"""The summary block in the PR body, and the order of the commits that it names.

A completed review writes the callout of the model, then the findings and the notes
that are only in the body, the notice, and then the commit that it read. A refresh
after a push changes the callout and adds the commit of the new summary:

    > [!NOTE] ...

    From the review of commit <reviewed>:

    **Faults that were there before this PR** ...

    Security faults that are older than this PR are not listed ...

    Reviewed commit <reviewed>.

    Summary of commit <summarized>.

The first and the last of these lines are there only when the two commits differ.
Each block in a public repository has the notice, so it does not show that the review
found such a fault. A private repository lists all faults and gets no notice.
"""

import re

from github import GitHubError, is_private_repo, pushes

START = "<!-- claude-code-review:summary -->"
END = "<!-- /claude-code-review:summary -->"
NEWER = "The PR has newer commits. Comment `/review` to review them."
OLDER = "Faults that were there before this PR"
NOTICE = (
    "Security faults that are older than this PR are not listed. To report a weakness, follow the "
    "`SECURITY.md` of this repository."
)

SHA = "[0-9a-f]{40,64}"
BLOCK = re.compile(rf"{START}[ \t]*\r?\n(?:(?!{START}).)*?{END}", re.DOTALL)
REVIEWED = re.compile(
    rf"{START}\n\n(?P<callout>> \[!NOTE\]\n(?:>[^\n]*\n)+)\n"
    rf"(?:From the review of commit {SHA}:\n\n)?(?P<findings>.*?)\n*"
    rf"Reviewed commit (?P<reviewed>{SHA})\.(?:\n\nSummary of commit (?P<summarized>{SHA})\.)?\n\n{END}",
    re.DOTALL,
)


def find(body):
    """Returns the match of the last block. The author can quote a marker in the text before it."""
    matches = list(BLOCK.finditer(body or ""))
    return matches[-1] if matches else None


def read(body):
    """Returns the parts of the block, or None when it is not from a completed review."""
    block = find(body)
    match = block and REVIEWED.fullmatch(block[0].replace("\r\n", "\n"))
    if not match:
        return None
    paragraphs = match["findings"].split("\n\n")
    return {
        "callout": match["callout"].rstrip(),
        "findings": "\n\n".join(text for text in paragraphs if text not in (NEWER, NOTICE)).strip(),
        "notice": NOTICE in paragraphs,
        "reviewed": match["reviewed"],
        "summarized": match["summarized"] or match["reviewed"],
    }


def wrap(*paragraphs):
    """Returns a block. A marker in the text would end it early, so the text gets none."""
    text = "\n\n".join(paragraph for paragraph in paragraphs if paragraph)
    return f"{START}\n\n{text.replace('<!--', '<!\u200b--')}\n\n{END}"


def notice():
    return "" if is_private_repo() else NOTICE


def without_older(findings):
    """Returns the text of the findings without the list of the faults that are older than the PR."""
    paragraphs = findings.split("\n\n")
    if (title := f"**{OLDER}**") in paragraphs:
        start = paragraphs.index(title)
        del paragraphs[start : start + 2]
    return "\n\n".join(paragraphs)


def render(callout, findings, reviewed, summarized, head):
    """Returns the block of a completed review. `findings` is text, and `head` is the head of the PR."""
    other = summarized != reviewed
    return wrap(
        callout,
        f"From the review of commit {reviewed}:" if other and findings else "",
        findings,
        notice(),
        NEWER if reviewed != head else "",
        f"Reviewed commit {reviewed}.",
        f"Summary of commit {summarized}." if other else "",
    )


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
