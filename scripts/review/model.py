#!/usr/bin/env python3
"""Runs Claude on a workspace that prepare.py wrote, and writes one JSON result.

  review   {"complete", "reason", "summary", "findings", "hold", "missing"} for
           publish.py; "hold" means that the findings can repeat an earlier thread,
           and "missing" names the shared files that the review did not see
  threads  the IDs of the threads whose fault is gone, for resolve.py
  summary  {"summary"} of the PR after a push, for refresh.py
  description  the same for a PR that no review reads

Claude can only read files in the workspace. It has no shell, and it loads no
settings, plugins, CLAUDE.md, or MCP servers. This script discards the result
when it has a credential in it. It prints no text of the model.

The result of a public repository has no security fault that is older than the PR.
The artifact and the log are public too, so the script takes these faults out before it
writes the result or starts the summary call, and no output says that it found one. A
review writes them to a second file for alerts.py, outside the workspace and after the
last call, so that no model reads it.

Env: ANTHROPIC_API_KEY, REVIEW_MODEL, OPUS_MODEL, CHECK_MODEL, EFFORT, MAX_TURNS,
REVIEW_BUDGET_USD, CHECK_BUDGET_USD, GITHUB_EVENT_PATH, GITHUB_STEP_SUMMARY.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from findings import checked, diff_lines, json_block, repo_path
from github import annotate, is_private_repo, set_output

PROMPTS = Path(__file__).parent / "prompts"
FIELDS = ("file", "line", "severity", "summary", "failure_scenario")
CREDENTIAL = re.compile(
    r"sk-ant-[A-Za-z0-9_-]{10,}|gh[pour]_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9._-]{20,}|github_pat_[A-Za-z0-9_]{20,}"
)
DISCARDED = "The output had a credential pattern, and the workflow discarded it."
UNCHECKED = (
    "The check of the faults that were there before this PR failed, so this review lists none of them."
)
NO_KEY = (
    "The secret ANTHROPIC_API_KEY is empty. Add this repository to the access list of the "
    "organization secret, and pass the secret by name in the caller."
)


class Incomplete(Exception):
    """The run has no usable result. The message has no text of the model."""


def has_credential(text):
    key = os.environ.get("ANTHROPIC_API_KEY")
    return bool(CREDENTIAL.search(text)) or bool(key and key in text)


def without_credentials(text):
    """Hides each credential in a text, so that a fault that quotes one still gets its alert."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    return CREDENTIAL.sub("[credential]", text.replace(key, "[credential]") if key else text)


def strings(value):
    """Yields each string in a JSON value, so an escape cannot hide a credential."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def ask(name, prompt, workspace, model, budget, timeout):
    """Runs one `claude -p` call and returns the reply, or raises Incomplete.

    The cost of the security call depends on the faults that it gets, so the log shows only how the call ended.
    """
    command = ["claude", "-p", prompt, "--model", model, "--effort", os.environ["EFFORT"]]
    command += ["--restricted", "--setting-sources", "", "--strict-mcp-config"]
    command += ["--permission-mode", "dontAsk", "--tools", "Read,Grep,Glob"]
    command += ["--max-turns", os.environ["MAX_TURNS"], "--max-budget-usd", budget]
    command += ["--no-session-persistence", "--output-format", "json"]
    env = dict(os.environ, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", DISABLE_AUTOUPDATER="1")
    try:
        done = subprocess.run(
            command, cwd=workspace, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise Incomplete(f"The {name} call did not end in {timeout // 60} minutes.")
    try:
        answer = json.loads(done.stdout)
        cost, subtype = answer.get("total_cost_usd") or 0, str(answer.get("subtype"))
    except (ValueError, AttributeError):
        raise Incomplete(f"The {name} call stopped with exit code {done.returncode} and no result.")
    spent = f", ${cost:.2f}, {(answer.get('duration_ms') or 0) // 1000}s"
    print(f"{name}: {subtype}{'' if name == 'security' else spent}", flush=True)
    if answer.get("is_error") or subtype != "success":
        # For an API error, the CLI writes the message itself, such as a low credit balance.
        detail = str(answer.get("result"))[:200] if answer.get("terminal_reason") == "api_error" else subtype
        raise Incomplete(f"The {name} call failed: {'hidden' if has_credential(detail) else detail}.")
    return answer.get("result") or ""


def check(name, workspace, *more):
    """Runs a small call with the prompt file of that name, and with the text of `more` files after it."""
    prompt = "\n".join((PROMPTS / f"{file}.md").read_text() for file in (name, *more))
    return ask(name, prompt, workspace, os.environ["CHECK_MODEL"], os.environ["CHECK_BUDGET_USD"], 420)


def numbers(name, workspace, limit):
    """Runs a small call that replies with a JSON list of item numbers."""
    try:
        reply = json_block(check(name, workspace))
    except ValueError:
        raise Incomplete(f"The {name} call gave no valid JSON block.")
    if not isinstance(reply, list) or not all(type(n) is int and 1 <= n <= limit for n in reply):
        raise Incomplete(f"The {name} call gave numbers that do not exist.")
    return set(reply)


def write_numbered(path, items, fields):
    rows = [{"number": n, **{field: item[field] for field in fields}} for n, item in enumerate(items, 1)]
    path.write_text(json.dumps(rows, indent=2))


def missing_files(workspace):
    """Returns the text of missing.txt, or an empty string."""
    path = workspace / "missing.txt"
    return path.read_text().strip() if path.exists() else ""


def review_model():
    """Returns OPUS_MODEL when the first line of the comment is `/review opus`, else REVIEW_MODEL.

    The text of the comment only selects one of the two IDs, and goes nowhere else.
    """
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        first = event["comment"]["body"].splitlines()[0]
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError):
        first = ""
    return os.environ["OPUS_MODEL" if first.rstrip() == "/review opus" else "REVIEW_MODEL"]


def find(workspace):
    """Runs /code-review and returns its findings, each with a changed file that can get its comment."""
    rules = [f"`rules/{path.name}`" for path in sorted((workspace / "rules").iterdir())]
    prompt = (PROMPTS / "review.md").read_text().strip().replace("{effort}", os.environ["EFFORT"])
    if rules:
        prompt += f" Follow the rules of this repository in {' and '.join(rules)}."
    if missing := missing_files(workspace):
        prompt += f"\n\n`shared/` is not complete:\n\n{missing}"
    model = review_model()
    print(f"Model of the full review: {model}", flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as file:
        file.write(f"Model of the full review: `{model}`\n")
    reply = ask("review", prompt, workspace, model, os.environ["REVIEW_BUDGET_USD"], 1080)
    try:
        findings = checked(json_block(reply))
    except ValueError as error:
        raise Incomplete(f"The review call gave no valid JSON block: {error}.")

    lines = diff_lines((workspace / "diff.patch").read_bytes().decode(errors="replace"))
    for finding in findings:
        finding["file"] = repo_path(finding["file"], workspace)
        finding["in_diff"] = finding["line"] in lines.get(finding["file"], ())
        cause = repo_path(finding["changed_file"] or "", workspace)
        places = [path for path in (finding["file"], cause) if path in lines]
        finding["changed_file"] = next(iter(places or lines), None)
    return findings


def without_older_security(findings, workspace):
    """Splits off the security faults that are older than the PR.

    Returns the other findings, these faults, and whether the check worked. Without a check,
    each fault that is older than the PR counts as a security fault, and `unclear` marks the
    ones that the review itself did not mark. The call runs also when it has no fault to
    check, because the log shows each call. Its file goes away before the next call, which
    can read the workspace.
    """
    older = [f for f in findings if f["severity"] == "pre_existing" and not f["security"]]
    path, checked_all = workspace / "older.json", True
    write_numbered(path, older, ("file", "line", "summary", "failure_scenario"))
    try:
        missed = numbers("security", workspace, len(older))
        older = [finding for n, finding in enumerate(older, 1) if n not in missed]
    except Incomplete:
        older, checked_all = [], False
    finally:
        path.unlink()
    kept = {id(finding) for finding in older}
    private = [f for f in findings if f["severity"] == "pre_existing" and id(f) not in kept]
    for fault in private:
        fault["unclear"] = not checked_all and not fault["security"]
    return [f for f in findings if f["severity"] != "pre_existing" or id(f) in kept], private, checked_all


def without_repeats(findings, workspace):
    """Returns the findings that no earlier thread has."""
    threads = json.loads((workspace / "threads.json").read_text())
    if findings and threads:
        write_numbered(workspace / "findings.json", findings, FIELDS)
        write_numbered(workspace / "earlier.json", threads, ("path", "line", "body"))
        repeated = numbers("repeats", workspace, len(findings))
        findings = [finding for n, finding in enumerate(findings, 1) if n not in repeated]
        print(f"{len(repeated)} findings repeat an earlier thread.")
    return findings


def summarize(workspace, *more):
    """Returns the callout for the PR body, without text before or after it."""
    lines = check("summary", workspace, *more).splitlines()
    starts = [n for n, line in enumerate(lines) if line.strip() == "> [!NOTE]"]
    if not starts:
        raise Incomplete("The summary call gave no summary.")
    callout = []
    for line in lines[starts[-1] :]:
        if not line.startswith(">"):
            break
        callout.append(line.rstrip())
    text = "\n".join(callout)
    if not re.search(r"^> \*\*(Low|Medium|High) Risk\*\*$", text, re.MULTILINE):
        raise Incomplete("The summary call gave no risk level.")
    return text


def review(workspace):
    """Returns the public result, the error for the log, and the faults for alerts.py.

    A later failure keeps these faults, because the next review can miss them.
    """
    private = []
    result = {"complete": False, "reason": "", "summary": "", "findings": [], "hold": True}
    result["missing"] = missing_files(workspace)
    try:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise Incomplete(NO_KEY)
        findings, checked_all, public = find(workspace), True, not is_private_repo()
        if public:
            findings, private, checked_all = without_older_security(findings, workspace)
        result["findings"] = findings
        result["findings"] = without_repeats(result["findings"], workspace)
        result["hold"] = False
        if not checked_all:
            raise Incomplete(UNCHECKED)
        # The summary rates the change, so it also gets a finding that an earlier thread has.
        caused = [finding for finding in findings if finding["severity"] != "pre_existing"]
        write_numbered(workspace / "findings.json", caused, FIELDS)
        result["summary"] = summarize(workspace, *(["public"] if public else []))
        result["complete"] = True
    except Incomplete as error:
        result["reason"] = str(error)
    if any(has_credential(text) for text in strings(result)):
        result = {"complete": False, "reason": DISCARDED, "summary": "", "findings": [], "hold": True}
    for fault in private:
        fault |= {field: without_credentials(fault[field]) for field in ("file", "summary", "failure_scenario")}
    return result, result["reason"], private


def check_threads(workspace):
    threads = json.loads((workspace / "threads.json").read_text())
    write_numbered(workspace / "threads.json", threads, ("path", "line", "body"))
    try:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise Incomplete(NO_KEY)
        fixed = numbers("threads", workspace, len(threads))
    except Incomplete as error:
        return [], str(error)
    return [thread["id"] for n, thread in enumerate(threads, 1) if n in fixed], ""


def summarize_push(workspace, note="push"):
    """Returns the summary of the PR, and the error for the log. `note` names the prompt file that tells what findings.json has."""
    threads = json.loads((workspace / "threads.json").read_text())
    write_numbered(workspace / "findings.json", threads, ("path", "line", "body"))
    try:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise Incomplete(NO_KEY)
        text = summarize(workspace, note)
        if has_credential(text):
            raise Incomplete(DISCARDED)
    except Incomplete as error:
        return {"summary": ""}, str(error)
    return {"summary": text}, ""


if __name__ == "__main__":
    mode, workspace, out = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3])
    if mode == "review":
        result, error, private = review(workspace)
        Path(sys.argv[4]).write_text(json.dumps(private))
    else:
        modes = {"threads": check_threads, "summary": summarize_push, "description": lambda w: summarize_push(w, "alone")}
        result, error = modes[mode](workspace)
    out.write_text(json.dumps(result))
    set_output("written", "true")
    if error:
        annotate(error)
        sys.exit(1)
