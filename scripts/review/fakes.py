"""Test doubles for the review scripts: a small Git repository, and fake `gh` and `claude` commands.

The fakes read their answers from files and record each call, so a test runs a
script the way the workflow does.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from github import FINDING

SCRIPTS = Path(__file__).parent

GH = f"""#!{sys.executable}
import json, os, pathlib, sys
arguments = sys.argv[1:]
method, path = arguments[arguments.index("--method") + 1], arguments[arguments.index("--method") + 2]
payload = json.load(sys.stdin) if "--input" in arguments else None
root = pathlib.Path(os.environ["FAKES"])
with open(root / "gh.log", "a") as log:
    log.write(json.dumps([method, path, payload]) + "\\n")
if path == "graphql":
    path = "resolve" if payload["query"].startswith("mutation") else f"threads {{payload['variables']['cursor']}}"
    if payload["query"].lstrip().startswith("query($owner:String!, $name:String!, $states"):
        if "stateReason(enableDuplicate:true)" not in payload["query"]:
            sys.exit("GitHub shows no DUPLICATE without enableDuplicate")
        path = f"issues {{payload['variables']['states'][0]}} {{payload['variables']['cursor']}}"
answer = json.loads((root / "gh.json").read_text()).get(f"{{method}} {{path}}")
if answer is None or "error" in answer:
    sys.exit((answer or {{}}).get("error", f"no saved answer for {{method}} {{path}}"))
print(json.dumps(answer["body"]))
"""

CLAUDE = f"""#!{sys.executable}
import json, os, pathlib, sys
root = pathlib.Path(os.environ["FAKES"])
with open(root / "claude.log", "a") as log:
    log.write(json.dumps({{"arguments": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
prompt = sys.argv[2]
for start, answer in json.loads((root / "claude.json").read_text()).items():
    if prompt.startswith(start):
        print(json.dumps(answer) if isinstance(answer, dict) else answer)
        sys.exit()
sys.exit("no saved reply")
"""

CALLOUT = "> [!NOTE]\n>\n> **Low Risk**\n>\n> Changes one file.\n>\n> **Overview**\n>\n> It adds a line."


def reply(text, **changes):
    return {"subtype": "success", "is_error": False, "total_cost_usd": 0.1, "duration_ms": 9, "result": text} | changes


def block(value):
    return f"I read the code.\n\n```json\n{json.dumps(value, indent=2)}\n```\n"


def finding(**changes):
    base = {
        "file": "main.txt",
        "line": 2,
        "severity": "important",
        "summary": "The new line is wrong.",
        "failure_scenario": "Read line 2. It gives the wrong text.",
        "security": False,
    }
    return base | changes


def thread(number, *authors, resolved=False, body=f"Old fault. {FINDING}", path="main.txt", line=2, subject="LINE"):
    """A review thread as GraphQL returns it. An author that starts with "person" is not a bot."""
    comments = [
        {"body": body if n == 0 else "An answer.",
         "author": {"__typename": "User" if author.startswith("person") else "Bot", "login": author}}
        for n, author in enumerate(authors or ["github-actions"])
    ]
    return {
        "id": f"PRRT_{number}",
        "isResolved": resolved,
        "path": path,
        "line": line,
        "originalLine": line,
        "subjectType": subject,
        "comments": {"totalCount": len(comments), "nodes": comments},
    }


def thread_page(threads, cursor=None):
    page = {"pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor}, "nodes": threads}
    return {"body": {"data": {"repository": {"pullRequest": {"reviewThreads": page}}}}}


def issue(number, title="Another bug", state="OPEN", body="Text.", reason=None, closed=None):
    """An issue as GraphQL returns it."""
    return {"number": number, "title": title, "body": body, "state": state, "stateReason": reason, "closedAt": closed}


def issue_page(issues, cursor=None):
    page = {"pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor}, "nodes": issues}
    return {"body": {"data": {"repository": {"issues": page}}}}


class ScriptTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.answers = {"POST threads None": thread_page([])}
        self.replies = {}
        (self.root / "bin").mkdir()
        for name, text in (("gh", GH), ("claude", CLAUDE)):
            (self.root / "bin" / name).write_text(text)
            (self.root / "bin" / name).chmod(0o755)
        self.env = {
            "PATH": f"{self.root}/bin:{os.environ['PATH']}",
            "HOME": str(self.root),
            "FAKES": str(self.root),
            "GH_TOKEN": "unused",
            "GH_REPO": "o/r",
            "PR_NUMBER": "7",
            "GITHUB_SERVER_URL": f"file://{self.root}",
            "GITHUB_OUTPUT": str(self.root / "output"),
            "GITHUB_STEP_SUMMARY": str(self.root / "job-summary"),
        }

    def run_script(self, name, *arguments):
        (self.root / "gh.json").write_text(json.dumps(self.answers))
        (self.root / "claude.json").write_text(json.dumps(self.replies))
        return subprocess.run(
            [sys.executable, str(SCRIPTS / name), *map(str, arguments)],
            env=self.env, cwd=self.root, capture_output=True, text=True,
        )

    def set_event(self, event):
        """Writes the event file of the run. Without it, the repository counts as public."""
        (self.root / "event.json").write_text(event if isinstance(event, str) else json.dumps(event))
        self.env["GITHUB_EVENT_PATH"] = str(self.root / "event.json")

    def log(self, name):
        path = self.root / f"{name}.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def outputs(self):
        path = self.root / "output"
        return dict(line.split("=", 1) for line in path.read_text().splitlines()) if path.exists() else {}
