#!/usr/bin/env python3
"""Create or update the findings issue, and post new findings to Slack.

The issue is in the calling repo. Its title and its hidden marker name the
scanned repo, so that one calling repo can hold an issue for each repo that it
scans.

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

MARKER = "<!-- image-vulnerability-findings:{} -->"
# The marker of a repo that scanned itself before the marker named a repo.
OLD_MARKER = "<!-- image-vulnerability-findings -->"
SEEN = re.compile(r"<!-- seen:([0-9a-f,]*) -->")
TITLE = "Image vulnerability findings"
AUTHOR = "github-actions[bot]"
BODY_LIMIT = 60_000
SEEN_LIMIT = 2000
SLACK_ROWS = 20
IDS_PER_ROW = 40

PATTERNS = {
    "image": r"[a-z0-9][a-z0-9._:/-]{0,254}",
    "tag": r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}|sha256:[0-9a-f]{64}|",
    "id": r"[A-Za-z][A-Za-z0-9.:_-]{1,63}",
    "package": r"[A-Za-z0-9@_./+:~ -]{1,200}",
    "fix": r"[A-Za-z0-9._+:~ -]{1,100}",
    "ref": r"[A-Za-z0-9][A-Za-z0-9._/+-]{0,200}",
    "date": r"[0-9T:.Z+-]{0,40}",
    "version": r"[A-Za-z0-9._+-]{0,40}",
    "repository": r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}",
}
SEVERITIES = {"Critical", "High", "Medium", "Low", "Negligible", "Unknown"}


class BadInput(ValueError):
    pass


def check(value, kind, source="findings.json"):
    if not isinstance(value, str) or not re.fullmatch(PATTERNS[kind], value):
        raise BadInput(f"{source} has a value that is not a valid {kind}")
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


def merged(rows):
    """Return one finding for each ID of an image, from the rows of its packages.

    A tag removes the finding only when it removes it from every package.
    """
    findings = {}
    for row in rows:
        identity = (row["image"], row["tag"], row["id"])
        finding = findings.get(identity)
        if finding is None:
            findings[identity] = {
                **{k: row[k] for k in ("image", "tag", "id", "kev")},
                "critical": row["severity"] == "Critical",
                "removedBy": list(row["removedBy"]),
            }
        else:
            finding["kev"] = finding["kev"] or row["kev"]
            finding["critical"] = finding["critical"] or row["severity"] == "Critical"
            finding["removedBy"] = [t for t in finding["removedBy"] if t in row["removedBy"]]
    return list(findings.values())


def key(finding):
    """Identify a finding across scans. A new tag of an image does not make it new."""
    text = "\n".join((finding["image"], finding["id"]))
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def order(finding):
    return not finding["removedBy"], not finding["kev"], finding["image"], finding["tag"], finding["id"]


def table(findings):
    """Return the rows of the issue table, one for each image and its newer tags.

    A row with many IDs is split, so that one image cannot fill the whole body.
    """
    groups = {}
    for finding in sorted(findings, key=order):
        identity = (tuple(finding["removedBy"]), finding["image"], finding["tag"])
        groups.setdefault(identity, []).append(finding)
    lines = []
    ordered = sorted(groups.items(), key=lambda g: (not g[0][0], not any(f["kev"] for f in g[1]), g[0][1], g[0][2]))
    for (tags, image, tag), group in ordered:
        for start in range(0, len(group), IDS_PER_ROW):
            part = group[start : start + IDS_PER_ROW]
            line = "| {} | `{}:{}` | {} | {} |\n".format(
                ", ".join(f"`{t}`" for t in tags) or "none",
                image,
                tag,
                ", ".join(f["id"] for f in part if f["kev"]) or "-",
                ", ".join(f["id"] for f in part if not f["kev"]) or "-",
            )
            lines.append((line, len(part)))
    return lines


def seen_keys(body):
    match = SEEN.search(body or "")
    return [k for k in match.group(1).split(",") if k] if match else []


def render(data, scanned, seen, run_url):
    """Return the issue body, with the findings that a newer tag removes first."""
    findings = merged(data["findings"])
    head = [
        MARKER.format(scanned),
        f"<!-- seen:{','.join(seen[-SEEN_LIMIT:])} -->",
        "Findings that need action in the container images: severity Critical, or in the CISA KEV catalog.",
        "Findings with a newer tag that removes them come first. A scan result is true on the date of the scan only.",
        "",
        f"- Repository: `{scanned}`",
        f"- Scan date: {data['scanDate']}",
        f"- Refs: {', '.join(f'`{r}`' for r in data['refs'])}",
        f"- Grype {data['grypeVersion']}, database built {data['dbBuilt']}",
        f"- Findings at the limit: {len(findings)} (each ID counts once for each image)",
        f"- Images not scanned: {data['notScanned']}",
        f"- [Full report]({run_url})",
        "",
    ]
    if not findings:
        return "\n".join(head + ["No finding is at the limit."]) + "\n"
    body = "\n".join(head + [
        "| Newer tag that removes them | Image | In CISA KEV | Critical, not in KEV |",
        "| --- | --- | --- | --- |",
    ]) + "\n"
    left = len(findings)
    for line, count in table(findings):
        if len(body) + len(line) > BODY_LIMIT:
            return body + f"\n{left} more findings are in the full report.\n"
        body += line
        left -= count
    return body


def slack_text(rows, scanned, issue_url):
    def escape(text):
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    lines = [f"{scanned}: {len(rows)} new image vulnerability findings."]
    for row in sorted(rows, key=order)[:SLACK_ROWS]:
        severity = "Critical" if row["critical"] else "below Critical"
        removes = f"removed by tag {', '.join(row['removedBy'])}" if row["removedBy"] else "no newer tag removes it"
        kev = ", known exploited" if row["kev"] else ""
        lines.append(escape(f"• {row['id']} ({severity}{kev}) in {row['image']}:{row['tag']}: {removes}"))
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


def find_issue(repository, scanned):
    """Return the issue of the calling repo with the findings of the scanned repo.

    Only an issue of the workflow counts. Repo names ignore case. A repo that
    scans itself also takes an issue with the old marker, and the next update
    gives it the new one.
    """
    pages = gh(
        f"repos/{repository}/issues?state=all&creator={AUTHOR.replace('[bot]', '%5Bbot%5D')}&per_page=100",
        "--paginate",
        "--slurp",
    )
    issues = [
        issue
        for page in pages
        for issue in page
        if "pull_request" not in issue and (issue.get("user") or {}).get("login") == AUTHOR
    ]
    markers = [MARKER.format(scanned)]
    if scanned.lower() == repository.lower():
        markers.append(OLD_MARKER)
    for marker in markers:
        matches = [i for i in issues if marker.lower() in (i.get("body") or "").lower()]
        if matches:
            return min(matches, key=lambda i: i["number"])
    return None


def post(webhook, text):
    request = urllib.request.Request(
        webhook, data=json.dumps({"text": text}).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=30):
        pass


def publish(data, repository, scanned, run_url, webhook):
    issue = find_issue(repository, scanned)
    rows = merged(data["findings"])
    if not issue and not rows:
        print("No finding is at the limit and there is no issue.")
        return
    seen = seen_keys(issue["body"]) if issue else []
    known = set(seen)
    new = [row for row in rows if key(row) not in known]
    # Without a webhook no finding counts as posted, so the first run that
    # has one posts them.
    # The keys of this scan go last, because the oldest keys are dropped.
    current = list(dict.fromkeys(key(row) for row in rows))
    recorded = [k for k in seen if k not in set(current)] + current if webhook else seen

    content = {"title": f"{TITLE}: {scanned}", "body": render(data, scanned, recorded, run_url)}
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
            post(webhook, slack_text(new, scanned, issue["html_url"]))
        except Exception as error:
            gh(
                f"repos/{repository}/issues/{int(issue['number'])}",
                "-X",
                "PATCH",
                payload={"body": render(data, scanned, seen, run_url)},
            )
            # The webhook URL is a secret and must not reach the log.
            raise SystemExit(f"Slack did not accept the message: {type(error).__name__}")
        print(f"Posted {len(new)} new findings to Slack.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("findings", help="Path of findings.json.")
    parser.add_argument(
        "--repository", default=os.environ.get("GITHUB_REPOSITORY"), help="Calling repo, which holds the issue."
    )
    parser.add_argument("--scanned-repository", help="Repo that was scanned. The default is the calling repo.")
    parser.add_argument("--run-url", required=True)
    parser.add_argument("--dry-run", action="store_true", help="Print the issue body and change nothing.")
    args = parser.parse_args(argv)
    with open(args.findings, encoding="utf-8") as handle:
        data = checked(json.load(handle))
    scanned = args.scanned_repository or args.repository
    if args.dry_run:
        # A dry run writes no issue, so it needs no real repo name.
        scanned = scanned or "owner/name"
    check(scanned, "repository", "--scanned-repository or --repository")
    if args.dry_run:
        print(render(data, scanned, [], args.run_url))
        return 0
    publish(data, args.repository, scanned, args.run_url, os.environ.get("WEBHOOK_URL", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
