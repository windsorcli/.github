"""Reads the findings of /code-review, and checks where GitHub accepts a comment."""

import json
import re

SEVERITIES = ("important", "nit", "pre_existing")


def json_block(reply):
    """Returns the value of the last ```json block of a reply, or raises ValueError."""
    blocks = re.findall(r"^```json[ \t]*\n(.*?)\n```[ \t]*$", reply, re.DOTALL | re.MULTILINE)
    if not blocks:
        raise ValueError("no JSON block")
    return json.loads(blocks[-1])


def checked(findings):
    """Returns the findings with only the known fields, or raises ValueError.

    `security` is false only when the finding says so. A missing or wrong value is true, and so
    is the category that /code-review gives to a security problem. `changed_file` is the file of
    the PR that gets the comment when the diff does not show the line.
    """
    if not isinstance(findings, list):
        raise ValueError("not a list")
    result = []
    for item in findings:
        if not isinstance(item, dict):
            raise ValueError("a finding is not an object")
        line = item.get("line")
        finding = {
            "file": item.get("file"),
            "line": line if type(line) is int and line > 0 else None,
            "severity": item.get("severity"),
            "summary": item.get("summary"),
            "failure_scenario": item.get("failure_scenario") or "",
            "security": item.get("security") is not False or item.get("category") == "security",
            "in_diff": item.get("in_diff") is True,
            "changed_file": item.get("changed_file") or None,
        }
        for field in ("file", "summary"):
            if not isinstance(finding[field], str) or not finding[field].strip():
                raise ValueError(f"a finding has no {field}")
        if not isinstance(finding["failure_scenario"], str):
            raise ValueError("failure_scenario is not text")
        if not isinstance(finding["changed_file"], str):
            finding["changed_file"] = None
        if finding["severity"] not in SEVERITIES:
            raise ValueError("a finding has an unknown severity")
        result.append(finding)
    return result


def repo_path(path, workspace):
    """Changes a path that the model reports to the path in the repository."""
    root = f"{workspace}/"
    if path.startswith(root):
        path = path[len(root) :]
    if path.startswith("head/") and not (workspace / "head" / path).exists():
        path = path[len("head/") :]
    return path


def diff_lines(patch):
    """Returns the files that a patch changes, with the lines at the PR head that its hunks show.

    It counts the lines of each hunk, so a changed line that looks like a file header does
    not start a file. A removed file has its old path and no lines, like on GitHub. So does a
    renamed or binary file with no hunk, under its new path. A name that Git quotes is left out.
    """
    files, path, old, new, line = {}, None, 0, 0, 0
    for text in patch.split("\n"):
        if old > 0 or new > 0:
            if text.startswith("\\"):
                continue
            if not text.startswith("-") and path:
                files.setdefault(path, set()).add(line)
            if not text.startswith("-"):
                line, new = line + 1, new - 1
            if not text.startswith("+"):
                old -= 1
        elif match := re.fullmatch(r"diff --git a/(.+) b/\1|rename to ([^\"].*)", text, re.DOTALL):
            files.setdefault(match[1] or match[2], set())
        elif text.startswith("+++ "):
            path = text[6:].rstrip("\t") if text.startswith("+++ b/") else None
        elif match := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", text):
            old = int(match[1] or 1)
            line, new = int(match[2]), int(match[3] or 1)
    return files
