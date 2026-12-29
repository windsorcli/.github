"""Findings from Grype JSON output."""

SEVERITIES = ["Critical", "High", "Medium", "Low", "Negligible", "Unknown"]


def parse(report):
    """Return the findings of one Grype report, keyed by (id, package).

    A finding is known exploited when Grype lists it, or a related
    vulnerability, in the CISA KEV catalog.
    """
    findings = {}
    for match in report.get("matches") or []:
        vulnerability = match.get("vulnerability") or {}
        related = match.get("relatedVulnerabilities") or []
        artifact = match.get("artifact") or {}
        vuln_id = vulnerability.get("id")
        package = artifact.get("name")
        if not vuln_id or not package:
            continue
        severity = vulnerability.get("severity")
        if severity not in SEVERITIES:
            severity = "Unknown"
        finding = findings.setdefault(
            (vuln_id, package),
            {
                "id": vuln_id,
                "package": package,
                "severity": severity,
                "kev": False,
                "aliases": set(),
                "versions": set(),
                "fix": set(),
            },
        )
        if SEVERITIES.index(severity) < SEVERITIES.index(finding["severity"]):
            finding["severity"] = severity
        finding["kev"] = finding["kev"] or bool(
            vulnerability.get("knownExploited")
            or any(entry.get("knownExploited") for entry in related)
        )
        finding["aliases"].update(
            entry["id"] for entry in related if entry.get("id") and entry["id"] != vuln_id
        )
        if artifact.get("version"):
            finding["versions"].add(artifact["version"])
        finding["fix"].update((vulnerability.get("fix") or {}).get("versions") or [])
    return findings


def vex_removed(report):
    """Return the matches that an OpenVEX statement removed."""
    removed = {}
    for match in report.get("ignoredMatches") or []:
        rules = [r for r in match.get("appliedIgnoreRules") or [] if r.get("namespace") == "vex"]
        if not rules:
            continue
        vuln_id = (match.get("vulnerability") or {}).get("id")
        package = (match.get("artifact") or {}).get("name")
        removed[(vuln_id, package)] = {
            "id": vuln_id,
            "package": package,
            "aliases": sorted(
                e["id"] for e in match.get("relatedVulnerabilities") or [] if e.get("id") != vuln_id
            ),
            "status": rules[0].get("vex-status"),
        }
    return removed


def at_limit(finding):
    """True for a finding that needs action: Critical, or known exploited."""
    return finding["severity"] == "Critical" or finding["kev"]


def count_by_severity(findings):
    counts = dict.fromkeys(SEVERITIES, 0)
    for finding in findings.values():
        counts[finding["severity"]] += 1
    return counts


def severity_totals(images):
    """Return the findings of the scanned images, counted by severity.

    A finding counts once for each package of each image.
    """
    totals = dict.fromkeys(SEVERITIES, 0)
    for image in images:
        if image.get("error"):
            continue
        for severity, count in count_by_severity(image["findings"]).items():
            totals[severity] += count
    return totals
