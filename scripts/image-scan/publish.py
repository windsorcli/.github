#!/usr/bin/env python3
"""Create or update the findings issue, and post new findings to Slack.

Reads `findings.json` from the scan job and treats it as untrusted data. It
checks each value, and passes values to `gh` and Slack only as JSON.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request

MARKER = "<!-- image-vulnerability-findings -->"
SEEN = re.compile(r"<!-- seen:([0-9a-f,]*) -->")
TITLE = "Image vulnerability findings"
AUTHOR = "github-actions[bot]"
BODY_LIMIT = 60_000
SEEN_LIMIT = 2000
SLACK_ROWS = 20

PATTERNS = {
    "image": r"[a-z0-9][a-z0-9._:/-]{0,254}",
    "tag": r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}|sha256:[0-9a-f]{64}|",
    "id": r"[A-Za-z][A-Za-z0-9.:_-]{1,63}",
    "package": r"[A-Za-z0-9@_./+:~ -]{1,200}",
    "fix": r"[A-Za-z0-9._+:~ -]{1,100}",
    "ref": r"[A-Za-z0-9][A-Za-z0-9._/+-]{0,200}",
    "date": r"[0-9T:.Z+-]{0,40}",
    "version": r"[A-Za-z0-9._+-]{0,40}",
}
SEVERITIES = {"Critical", "High", "Medium", "Low", "Negligible", "Unknown"}


class BadInput(ValueError):
    pass


def check(value, kind):
    if not isinstance(value, str) or not re.fullmatch(PATTERNS[kind], value):
        raise BadInput(f"findings.json has a value that is not a valid {kind}")
    return value


def checked(document):
    """Return a copy of the findings that holds only checked values."""
    rows = []
    for row in document["findings"]:
        if row["severity"] not in SEVERITIES or not isinstance(row["kev"], bool):
            raise BadInput("findings.json has a finding that is not valid")
        rows.append(
            {
                "image": check(row["image"], "image"),
                "tag": check(row["tag"], "tag"),
                "id": check(row["id"], "id"),
                "package": check(row["package"], "package"),
                "severity": row["severity"],
                "kev": row["kev"],
                "fix": [check(v, "fix") for v in row["fix"] if re.fullmatch(PATTERNS["fix"], v)],
                "removedBy": [check(v, "tag") for v in row["removedBy"]],
                "refs": [check(v, "ref") for v in row["refs"]],
            }
        )
    return {
        "findings": rows,
        "refs": [check(v, "ref") for v in document["refs"]],
        "notScanned": len(document["notScanned"]),
        "scanDate": check(document["scanDate"], "date"),
        "dbBuilt": check(document["dbBuilt"], "date"),
        "grypeVersion": check(document["grypeVersion"], "version"),
    }


def key(row):
    """Identify a finding across scans. A new tag of an image does not make it new."""
    text = "\n".join((row["image"], row["id"], row["package"]))
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def order(row):
    return not row["removedBy"], row["severity"] != "Critical", not row["kev"], row["image"], row["id"], row["package"]


def seen_keys(body):
    match = SEEN.search(body or "")
    return [k for k in match.group(1).split(",") if k] if match else []


def render(data, seen, run_url):
    """Return the issue body, with the findings that a newer tag removes first."""
    rows = sorted(data["findings"], key=order)
    head = [
        MARKER,
        f"<!-- seen:{','.join(seen[-SEEN_LIMIT:])} -->",
        "Findings that need action in the container images: severity Critical, or in the CISA KEV catalog.",
        "Findings with a newer tag that removes them come first. A scan result is true on the date of the scan only.",
        "",
        f"- Scan date: {data['scanDate']}",
        f"- Refs: {', '.join(f'`{r}`' for r in data['refs'])}",
        f"- Grype {data['grypeVersion']}, database built {data['dbBuilt']}",
        f"- Findings at the limit: {len(rows)}",
        f"- Images not scanned: {data['notScanned']}",
        f"- [Full report]({run_url})",
        "",
    ]
    if not rows:
        return "\n".join(head + ["No finding is at the limit."]) + "\n"
    body = "\n".join(head + [
        "| Newer tag that removes it | Image | ID | Package | Severity | KEV | Fixed in |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]) + "\n"
    for number, row in enumerate(rows):
        line = "| {} | `{}:{}` | {} | `{}` | {} | {} | {} |\n".format(
            ", ".join(f"`{t}`" for t in row["removedBy"]) or "none",
            row["image"],
            row["tag"],
            row["id"],
            row["package"],
            row["severity"],
            "yes" if row["kev"] else "no",
            ", ".join(f"`{v}`" for v in row["fix"]) or "-",
        )
        if len(body) + len(line) > BODY_LIMIT:
            return body + f"\n{len(rows) - number} more findings are in the full report.\n"
        body += line
    return body


def slack_text(rows, repository, issue_url):
    def escape(text):
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    lines = [f"{repository}: {len(rows)} new image vulnerability findings."]
    for row in sorted(rows, key=order)[:SLACK_ROWS]:
        removes = f"removed by tag {', '.join(row['removedBy'])}" if row["removedBy"] else "no newer tag removes it"
        kev = ", known exploited" if row["kev"] else ""
        lines.append(escape(f"• {row['id']} ({row['severity']}{kev}) in {row['image']}:{row['tag']}: {removes}"))
    if len(rows) > SLACK_ROWS:
        lines.append(f"{len(rows) - SLACK_ROWS} more are in the issue.")
    lines.append(issue_url)
    return "\n".join(lines)


def gh(*arguments, payload=None):
    result = subprocess.run(
        ["gh", "api", *arguments] + (["--input", "-"] if payload is not None else []),
        input=json.dumps(payload) if payload is not None else None,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout) if result.stdout.strip() else None


def find_issue(repository):
    """Return the findings issue of the repo. Only an issue of the workflow counts."""
    pages = gh(
        f"repos/{repository}/issues?state=all&creator={AUTHOR.replace('[bot]', '%5Bbot%5D')}&per_page=100",
        "--paginate",
        "--slurp",
    )
    matches = [
        issue
        for page in pages
        for issue in page
        if "pull_request" not in issue
        and (issue.get("user") or {}).get("login") == AUTHOR
        and MARKER in (issue.get("body") or "")
    ]
    return min(matches, key=lambda i: i["number"], default=None)


def post(webhook, text):
    request = urllib.request.Request(
        webhook, data=json.dumps({"text": text}).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=30):
        pass


def publish(data, repository, run_url, webhook):
    issue = find_issue(repository)
    rows = data["findings"]
    if not issue and not rows:
        print("No finding is at the limit and there is no issue.")
        return
    seen = seen_keys(issue["body"]) if issue else []
    known = set(seen)
    new = [row for row in rows if key(row) not in known]
    # Without a webhook no finding counts as posted, so the first run that
    # has one posts them.
    recorded = seen + list(dict.fromkeys(key(row) for row in new)) if webhook else seen

    content = {"title": TITLE, "body": render(data, recorded, run_url)}
    if issue:
        if rows:
            content["state"] = "open"
        issue = gh(f"repos/{repository}/issues/{int(issue['number'])}", "-X", "PATCH", payload=content)
    else:
        issue = gh(f"repos/{repository}/issues", "-X", "POST", payload=content)
    print(f"Updated {issue['html_url']}")

    if not webhook:
        print("No Slack webhook is set, so nothing is posted to Slack.")
    elif new:
        try:
            post(webhook, slack_text(new, repository, issue["html_url"]))
        except Exception as error:
            gh(
                f"repos/{repository}/issues/{int(issue['number'])}",
                "-X",
                "PATCH",
                payload={"body": render(data, seen, run_url)},
            )
            # The webhook URL is a secret and must not reach the log.
            raise SystemExit(f"Slack did not accept the message: {type(error).__name__}")
        print(f"Posted {len(new)} new findings to Slack.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("findings", help="Path of findings.json.")
    parser.add_argument("--repository", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--dry-run", action="store_true", help="Print the issue body and change nothing.")
    args = parser.parse_args(argv)
    with open(args.findings, encoding="utf-8") as handle:
        data = checked(json.load(handle))
    if args.dry_run:
        print(render(data, [], args.run_url))
        return 0
    publish(data, args.repository, args.run_url, os.environ.get("WEBHOOK_URL", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
