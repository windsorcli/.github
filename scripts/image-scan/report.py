"""Render the Markdown report of one ref."""

import findings as finding_rules
import vex

FIRST_LINE = "This result is true on the date of the scan only."


def cell(value):
    """Make a value safe for a Markdown table cell."""
    text = " ".join(str(value).split())
    for character in "|`<>[]":
        text = text.replace(character, " ")
    return text.strip() or "-"


def table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    lines += ["| " + " | ".join(cell(value) for value in row) + " |" for row in rows]
    return lines + [""]


def order(finding):
    return finding_rules.SEVERITIES.index(finding["severity"]), not finding["kev"], finding["id"]


def render(ref):
    """Render the report for one ref.

    `ref` holds the ref name, commit, BOM digest, scan facts, one entry per
    image in `images`, and the parent blueprints in `inherited`.
    """
    scanned = [image for image in ref["images"] if not image.get("error")]
    failed = [image for image in ref["images"] if image.get("error")]
    lines = [
        FIRST_LINE,
        "",
        f"# Vulnerability report for `{cell(ref['ref'])}`",
        "",
        f"- Scan date: {ref['scanDate']}",
        f"- Commit: `{ref['commit']}`",
        f"- Grype version: {cell(ref['grypeVersion'])}",
        f"- Vulnerability database build date: {cell(ref['dbBuilt'])}",
        "- Platform: linux/amd64",
        f"- BOM digest: `sha256:{ref['bomDigest']}`",
        f"- Images: {len(ref['images'])}, scanned: {len(scanned)}, not scanned: {len(failed)}",
        "",
    ]
    inherited = ref["inherited"]
    if inherited["parents"]:
        lines += ["## Parent blueprints", ""]
        lines += [f"Images left out because a parent blueprint has them: {inherited['images']}. This report does not cover them. Only a scan of the parent at the digest below does.", ""]
        lines += table(
            ["Parent", "Tag", "Digest", "Images"],
            [[p["name"], p["tag"], p["digest"], p["images"]] for p in inherited["parents"]],
        )
    totals = finding_rules.severity_totals(scanned)
    lines += ["## All findings by severity", ""]
    lines += table(finding_rules.SEVERITIES, [[totals[s] for s in finding_rules.SEVERITIES]])
    lines += ["The file `vulnerability-report.json.gz` has every finding.", ""]

    lines += ["## Not scanned", ""]
    lines += table(["Image", "Reason"], [[i["image"], i["error"]] for i in failed]) if failed else ["None.", ""]

    limit_rows = []
    for image in scanned:
        newer = image.get("newer") or []
        for finding in sorted(filter(finding_rules.at_limit, image["findings"].values()), key=order):
            removes = [n["tag"] for n in newer if not n.get("error") and (finding["id"], finding["package"]) not in n["findings"]]
            limit_rows.append(
                [
                    f"{image['name']}:{image['tag']}",
                    finding["id"],
                    finding["package"],
                    ", ".join(sorted(finding["versions"])),
                    finding["severity"],
                    "yes" if finding["kev"] else "no",
                    ", ".join(sorted(finding["fix"])),
                    ", ".join(removes),
                ]
            )
    lines += ["## Findings at the limit", "", "Critical, or in the CISA KEV catalog.", ""]
    header = ["Image", "ID", "Package", "Version", "Severity", "KEV", "Fixed in", "Removed by tag"]
    lines += table(header, limit_rows) if limit_rows else ["None.", ""]

    comparisons = []
    for image in scanned:
        for newer in image.get("newer") or []:
            name = f"{image['name']}:{image['tag']}"
            if newer.get("error"):
                comparisons.append([name, newer["tag"], "not compared: " + newer["error"], "-", "-"])
                continue
            removed = {k: v for k, v in image["findings"].items() if k not in newer["findings"]}
            known = set(image["findings"]) | set(image.get("vexRemoved", {}))
            added = {k: v for k, v in newer["findings"].items() if k not in known}
            comparisons.append(
                [
                    name,
                    newer["tag"],
                    summary(removed),
                    summary(added),
                    ", ".join(sorted(f"{f['id']} ({f['package']})" for f in added.values() if finding_rules.at_limit(f))),
                ]
            )
    notes = [f"{i['name']}:{i['tag']}: {i['newerError']}" for i in scanned if i.get("newerError")]
    lines += ["## Newer tags", "", "For each image with a finding at the limit.", ""]
    header = ["Image", "Newer tag", "Removes", "Adds", "Adds at the limit"]
    lines += table(header, comparisons) if comparisons else ["None.", ""]
    if notes:
        lines += ["Tags not listed:", ""] + [f"- {cell(note)}" for note in notes] + [""]

    removed_rows = []
    for image in scanned:
        for removed in image.get("vexRemoved", {}).values():
            removed_rows.append(
                [
                    f"{image['name']}:{image['tag']}",
                    removed["id"],
                    removed["package"],
                    removed["status"],
                    removed["justification"],
                    removed["impact"],
                ]
            )
    lines += ["## Removed by an OpenVEX statement", ""]
    header = ["Image", "ID", "Package", "Status", "Justification", "Impact statement"]
    lines += table(header, removed_rows) if removed_rows else ["None.", ""]

    lines += ["## OpenVEX statements older than 6 months", ""]
    old = [[", ".join(sorted(vex.names(s))), s["status"], date] for s, date in ref.get("stale", [])]
    lines += table(["Vulnerability", "Status", "Last change"], old) if old else ["None.", ""]
    return "\n".join(lines)


def summary(findings):
    counts = finding_rules.count_by_severity(findings)
    parts = [f"{count} {severity}" for severity, count in counts.items() if count]
    return ", ".join(parts) or "none"
