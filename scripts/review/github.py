"""GitHub access for the review scripts, through the gh CLI and GH_TOKEN."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

BOTS = {"github-actions", "claude"}

# Other workflows also write as github-actions. The second form is the comment of
# the review workflows that this one replaces.
FINDING = "<!-- claude-code-review:finding -->"
IS_FINDING = re.compile(re.escape(FINDING) + "|_(Low|Medium|High) Severity_")

THREADS = """
query($owner:String!, $name:String!, $number:Int!, $cursor:String) {
  repository(owner:$owner, name:$name) { pullRequest(number:$number) {
    reviewThreads(first:100, after:$cursor) {
      pageInfo { hasNextPage endCursor }
      nodes { id isResolved path line originalLine subjectType
        comments(first:100) { totalCount nodes { body author { __typename login } } } }
    } } }
}"""

RESOLVE = "mutation($id:ID!) { resolveReviewThread(input:{threadId:$id}) { thread { id } } }"


class GitHubError(Exception):
    pass


def gh(path, method="GET", payload=None):
    command = ["gh", "api", "--method", method, path]
    if payload is not None:
        command += ["--input", "-"]
    done = subprocess.run(
        command, input=None if payload is None else json.dumps(payload), capture_output=True, text=True
    )
    if done.returncode:
        raise GitHubError(f"{method} {path}: {done.stderr.strip() or done.stdout.strip()}")
    return json.loads(done.stdout) if done.stdout.strip() else None


def graphql(query, **variables):
    answer = gh("graphql", "POST", {"query": query, "variables": variables})
    if answer.get("errors"):
        raise GitHubError(f"graphql: {answer['errors'][0].get('message')}")
    return answer["data"]


def pushes(head, count):
    """Returns the last pushes to the branch of a PR, the newest first. `head` is the head object of the PR."""
    if not head["repo"]:
        raise GitHubError("The repository of the PR branch does not exist.")
    ref = quote(f"refs/heads/{head['ref']}", safe="")
    return gh(f"repos/{head['repo']['full_name']}/activity?ref={ref}&per_page={count}")


def is_bot(comment):
    author = comment["author"] or {}
    return author.get("__typename") == "Bot" and author.get("login") in BOTS


def bot_threads(repo, number):
    """Returns the threads that the review bot started.

    `answered` is true when a person wrote in the thread, or when it has more
    comments than one page shows.
    """
    owner, name = repo.split("/")
    threads, cursor = [], None
    while True:
        data = graphql(THREADS, owner=owner, name=name, number=int(number), cursor=cursor)
        page = data["repository"]["pullRequest"]["reviewThreads"]
        for node in page["nodes"]:
            comments = node["comments"]["nodes"]
            if not comments or not is_bot(comments[0]) or not IS_FINDING.search(comments[0]["body"]):
                continue
            threads.append(
                {
                    "id": node["id"],
                    "resolved": node["isResolved"],
                    "answered": node["comments"]["totalCount"] > len(comments)
                    or not all(is_bot(comment) for comment in comments),
                    "path": node["path"],
                    # GitHub gives line 1 to a comment on a file.
                    "line": None if node["subjectType"] == "FILE" else node["line"] or node["originalLine"],
                    "body": comments[0]["body"],
                }
            )
        if not page["pageInfo"]["hasNextPage"]:
            return threads
        cursor = page["pageInfo"]["endCursor"]


def open_threads(threads):
    return [thread for thread in threads if not thread["resolved"] and not thread["answered"]]


def is_private_repo():
    """Says whether the event of the run is from a private repository. An unknown value counts as public."""
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        return event["repository"]["private"] is True
    except (KeyError, OSError, TypeError, ValueError):
        return False


def pr_number():
    number = os.environ.get("PR_NUMBER", "")
    if not re.fullmatch(r"[0-9]+", number):
        fail("PR_NUMBER is not a number.")
    return number


def set_output(name, value):
    with open(os.environ["GITHUB_OUTPUT"], "a") as file:
        file.write(f"{name}={value}\n")


def write_job_summary(title, *rows):
    """Adds a title and lines to the job summary, which is as public as the repository."""
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as file:
        file.write(f"**{title}**\n\n" + "".join(f"{row}\n" for row in rows) + "\n")


def annotate(message, level="error"):
    """Prints an annotation on one line, so its text cannot start a second workflow command."""
    text = str(message).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{level}::{text}", flush=True)


def fail(message):
    annotate(message)
    sys.exit(1)
