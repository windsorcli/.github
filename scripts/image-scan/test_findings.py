import unittest

import findings


def match(vuln_id, package, severity, related=None, kev=False):
    vulnerability = {"id": vuln_id, "severity": severity, "fix": {"versions": ["2.0"]}}
    if kev:
        vulnerability["knownExploited"] = [{}]
    return {
        "vulnerability": vulnerability,
        "relatedVulnerabilities": related or [],
        "artifact": {"name": package, "version": "1.0"},
    }


class ParseTest(unittest.TestCase):
    def test_limit_is_critical_or_known_exploited(self):
        report = {
            "matches": [
                match("CVE-1", "a", "Critical"),
                match("CVE-2", "b", "High", kev=True),
                match("CVE-3", "c", "High"),
                match("GHSA-x", "d", "Low", related=[{"id": "CVE-4", "knownExploited": [{}]}]),
            ]
        }
        parsed = findings.parse(report)
        self.assertEqual(
            sorted(k[0] for k, v in parsed.items() if findings.at_limit(v)), ["CVE-1", "CVE-2", "GHSA-x"]
        )
        self.assertEqual(parsed[("GHSA-x", "d")]["aliases"], {"CVE-4"})

    def test_one_finding_for_each_id_and_package(self):
        report = {"matches": [match("CVE-1", "a", "Low"), match("CVE-1", "a", "Critical")]}
        parsed = findings.parse(report)
        self.assertEqual(parsed[("CVE-1", "a")]["severity"], "Critical")
        self.assertEqual(len(parsed), 1)

    def test_vex_removed_lists_only_vex_rules(self):
        vex_match = dict(match("CVE-1", "a", "High"), appliedIgnoreRules=[{"namespace": "vex", "vex-status": "not_affected", "vex-justification": "component_not_present"}])
        other = dict(match("CVE-2", "b", "High"), appliedIgnoreRules=[{"namespace": ""}])
        removed = findings.vex_removed({"ignoredMatches": [vex_match, other]})
        self.assertEqual(list(removed), [("CVE-1", "a")])
        self.assertEqual(removed[("CVE-1", "a")]["justification"], "component_not_present")


if __name__ == "__main__":
    unittest.main()
