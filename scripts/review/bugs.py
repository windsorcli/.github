#!/usr/bin/env python3
"""Finds the older bugs of a review that get an issue, and the ones that have an issue.

  prepare  reads the result of model.py and the issues of the repository, and writes
           the workspace
  compare  runs two small model calls on the workspace, and writes {"bugs"} for
           issues.py

The first call describes the bugs and leaves out the nits. It does not see the issues.
Anyone can write the text of an issue, so the second call, which reads them, can only
reply with numbers, and compare() accepts only the numbers that it gave to the call.

An error stops the script and no issue is filed. The faults are in the PR body before
this script starts, so they stay there.

Sets the output found to "true" when prepare wrote a workspace, and when compare wrote
a result.

Env for prepare: GH_TOKEN, GH_REPO, PR_NUMBER. Env for compare:
ANTHROPIC_API_KEY, CHECK_MODEL, EFFORT, MAX_TURNS, CHECK_BUDGET_USD.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from findings import checked, json_block
from github import GitHubError, fail, gh, graphql, pr_number, set_output
from issues import bug_branch
from model import DISCARDED, NO_KEY, Incomplete, check, has_credential, strings, write_numbered

ISSUES = """
query($owner:String!, $name:String!, $states:[IssueState!], $filter:IssueFilters, $cursor:String) {
  repository(owner:$owner, name:$name) {
    issues(first:100, after:$cursor, states:$states, filterBy:$filter, orderBy:{field:UPDATED_AT, direction:DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes { number title body state stateReason(enableDuplicate:true) closedAt }
    } }
}"""

MAX_PAGES = 5
CLOSED_DAYS = 90
MAX_ISSUE_TEXT = 6000


def ordinary(result):
    """Returns the older findings that can get an issue: not a security fault, and with a place and a scenario.

    Only the mark `false` says that a finding is not a security fault.
    """
    if result["complete"] is not True or result["hold"] is not False:
        return []
    kept, places = [], set()
    for finding in checked(result["findings"]):
        place = (finding["file"], finding["line"])
        if (
            finding["severity"] == "pre_existing"
            and finding.get("security") is False
            and finding["line"]
            and finding["failure_scenario"].strip()
            and place not in places
        ):
            places.add(place)
            kept.append(finding)
    return kept


def is_file(repo, path, branch):
    """Says whether the branch has the file. A bug that is older than the PR is in such a file."""
    if not path.isprintable() or {"", ".", ".."} & set(path.split("/")):
        return False
    try:
        answer = gh(f"repos/{repo}/contents/{quote(path)}?ref={quote(branch, safe='')}")
    except GitHubError as error:
        if "HTTP 404" in str(error):
            return False
        raise
    return isinstance(answer, dict) and answer.get("type") == "file"


def read_issues(repo, state, since=None):
    """Returns the issues in one state, or raises GitHubError when there are more than it can read."""
    owner, name = repo.split("/")
    issues, cursor = [], None
    for _ in range(MAX_PAGES):
        data = graphql(
            ISSUES, owner=owner, name=name, states=[state], filter={"since": since} if since else {}, cursor=cursor
        )
        page = data["repository"]["issues"]
        issues += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return issues
        cursor = page["pageInfo"]["endCursor"]
    raise GitHubError(f"The repository has more than {MAX_PAGES * 100} issues in the state {state}, so they cannot be compared.")


def known_issues(repo):
    """Returns the open issues, and those that somebody closed in the last days. A closed duplicate has an original."""
    since = (datetime.now(timezone.utc) - timedelta(days=CLOSED_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    closed = [
        issue
        for issue in read_issues(repo, "CLOSED", since)
        if (issue["closedAt"] or "") >= since and issue["stateReason"] != "DUPLICATE"
    ]
    return read_issues(repo, "OPEN") + closed


def prepare(source, workspace):
    repo = os.environ["GH_REPO"]
    found = ordinary(json.loads(source.read_text()))
    if found:
        branch = bug_branch(gh(f"repos/{repo}/pulls/{pr_number()}"), repo)
        found = [finding for finding in found if is_file(repo, finding["file"], branch)] if branch else []
    if not found:
        print("No older bug can get an issue.")
        return
    issues = known_issues(repo)
    (workspace / "bugs").mkdir(parents=True)
    (workspace / "known" / "issues").mkdir(parents=True)
    write_numbered(workspace / "bugs" / "findings.json", found, ("file", "line", "summary", "failure_scenario"))
    rows = [{field: issue[field] for field in ("number", "title", "state")} for issue in issues]
    (workspace / "known" / "issues.json").write_text(json.dumps(rows, indent=1))
    for issue in issues:
        text = f"{issue['title']}\n\n{(issue['body'] or '')[:MAX_ISSUE_TEXT]}\n"
        (workspace / "known" / "issues" / f"{int(issue['number'])}.md").write_text(text)
    set_output("found", "true")


def objects(name, workspace, fields):
    """Runs a small call that replies with a JSON list of objects, and checks the type of each field."""
    try:
        reply = json_block(check(name, workspace))
    except ValueError:
        raise Incomplete(f"The {name} call gave no valid JSON block.")
    if not isinstance(reply, list) or not all(isinstance(item, dict) for item in reply):
        raise Incomplete(f"The {name} call gave no list of objects.")
    for item in reply:
        for field, kind in fields.items():
            value = item.get(field)
            if type(value) is not kind or (kind is str and not value.strip()):
                raise Incomplete(f"The {name} call gave an object with no valid {field}.")
    return reply


def describe(workspace):
    """Returns the real bugs of findings.json, each with a title, a trigger, and a result."""
    findings = json.loads((workspace / "findings.json").read_text())
    text = {"title": str, "trigger": str, "result": str}
    described = {item["number"]: item for item in objects("bugs", workspace, {"number": int} | text)}
    if not described.keys() <= set(range(1, len(findings) + 1)):
        raise Incomplete("The bugs call gave numbers that do not exist.")
    return [
        {field: finding[field] for field in ("file", "line", "summary")}
        | {field: described[finding["number"]][field] for field in text}
        | {"issue": None, "closed": False}
        for finding in findings
        if finding["number"] in described
    ]


def link(bugs, workspace):
    """Sets `issue` and `closed` of each bug that the repository has an issue for."""
    states = {issue["number"]: issue["state"] for issue in json.loads((workspace / "issues.json").read_text())}
    if not bugs or not states:
        return
    write_numbered(workspace / "bugs.json", bugs, ("file", "title", "trigger", "result"))
    for match in objects("known", workspace, {"bug": int, "issue": int}):
        if not 1 <= match["bug"] <= len(bugs) or match["issue"] not in states:
            raise Incomplete("The known call gave numbers that do not exist.")
        bugs[match["bug"] - 1] |= {"issue": match["issue"], "closed": states[match["issue"]] == "CLOSED"}


def compare(workspace, out):
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise Incomplete(NO_KEY)
    bugs = describe(workspace / "bugs")
    link(bugs, workspace / "known")
    if any(has_credential(text) for text in strings(bugs)):
        raise Incomplete(DISCARDED)
    if not bugs:
        print("No older fault is a bug that can get an issue.")
        return
    out.write_text(json.dumps({"bugs": bugs}))
    set_output("found", "true")


if __name__ == "__main__":
    try:
        {"prepare": prepare, "compare": compare}[sys.argv[1]](Path(sys.argv[2]), Path(sys.argv[3]))
    except (GitHubError, Incomplete) as error:
        fail(f"No issue is filed, and the PR body keeps the faults. {error}")
    except (OSError, ValueError, KeyError, TypeError):
        fail("No issue is filed, and the PR body keeps the faults. The result of the review is not valid.")
