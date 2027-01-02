"""Makes the text of a finding safe to show on GitHub.

The text comes from a model that read the code of a PR, which can be from a fork.
"""

import re
import unicodedata

BREAK = "\u200b"
# A row of a list has a place, a summary, and a scenario. It can be the only record of a bug.
MAX_ROW = 10000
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
    break, because the scripts look for markers in code spans too. Text that shares a line MUST
    be joined before this call, because a backtick in one part can pair with one in the next.
    """
    text = " ".join(text.split())
    text = "".join(character for character in text if not unicodedata.category(character).startswith("C"))
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    parts = [text] if re.search(r"``|\\`", text) else re.split(r"(`[^`]+`)", text)
    parts[::2] = [ACTIVE.sub(lambda match: match[0] + BREAK, part) for part in parts[::2]]
    parts[::2] = [COMMIT.sub(lambda match: BREAK.join(re.findall(".{1,6}", match[0])), part) for part in parts[::2]]
    return "".join(parts).replace("<!--", f"<!{BREAK}--")


def place(finding):
    """Returns the file and the line of a finding as a code span. The caller cleans it with its line."""
    line = f":{finding['line']}" if finding["line"] else ""
    return f"`{finding['file'].replace('`', '')}{line}`"
