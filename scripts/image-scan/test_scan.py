import argparse
import json
import os
import tempfile
import unittest
from unittest import mock

import publish
import report
import scan


def image(name, *severities):
    findings = {
        (f"CVE-{number}", "openssl"): {
            "id": f"CVE-{number}",
            "package": "openssl",
            "severity": severity,
            "kev": False,
            "versions": {"1.0"},
            "fix": set(),
        }
        for number, severity in enumerate(severities)
    }
    return {"image": f"{name}:1", "name": name, "tag": "1", "findings": findings}


def ref(name, *images):
    return {
        "ref": name,
        "commit": "abc",
        "bomDigest": "ab",
        "scanDate": "2026-01-01T00:00:00Z",
        "grypeVersion": "1.0.0",
        "dbBuilt": "2026-01-01T00:00:00Z",
        "images": list(images),
    }


class ScanTest(unittest.TestCase):
    def test_failure_names_the_registry_error(self):
        stderr = (
            "[0001] ERROR failed to catalog: errors occurred\n"
            "  - oci-registry: mismatched platform (expected linux/amd64)\n"
            "  - oci-model: not an OCI model artifact\n"
        )
        self.assertEqual(scan.failure(stderr), "oci-registry: mismatched platform (expected linux/amd64)")
        self.assertEqual(scan.failure(""), "")

    def test_refs(self):
        self.assertEqual(scan.parse_refs("main\nv1.0.0, main\n"), ["main", "v1.0.0"])
        for bad in ("", "-x", "a..b", "a;b", "$(x)"):
            with self.assertRaises(SystemExit, msg=bad):
                scan.parse_refs(bad)

    def test_bom_images(self):
        bom = (
            '{"components":[{"type":"application","name":"a"},'
            '{"type":"container","name":"docker.io/x/y","version":"1.0","hashes":[{"alg":"SHA-256","content":"ab"}]},'
            '{"type":"container","name":"q.io/z","version":"2.0"}]}'
        )
        self.assertEqual(
            [i["image"] for i in scan.bom_images(bom)], ["docker.io/x/y:1.0@sha256:ab", "q.io/z:2.0"]
        )

    def test_a_given_vex_file_replaces_the_file_of_the_ref(self):
        document = {
            "@context": "https://openvex.dev/ns/v0.2.0",
            "@id": "ref",
            "author": "a",
            "version": 1,
            "timestamp": "2026-01-01T00:00:00Z",
            "statements": [],
        }
        with tempfile.TemporaryDirectory() as work:
            own = os.path.join(work, "tree-abc", scan.VEX_PATH)
            given = os.path.join(work, "given.openvex.json")
            os.makedirs(os.path.dirname(own))
            for path, name in ((own, "ref"), (given, "given")):
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(dict(document, **{"@id": name}), handle)
            for vex_path, expected in (("", "ref"), (given, "given"), (given + ".missing", None)):
                args = argparse.Namespace(context="", all_artifacts="true", vex=vex_path)
                with mock.patch.object(scan, "run", return_value=mock.Mock(stdout="{}")):
                    found = scan.read_bom("repo", "abc", work, args)[1]
                self.assertEqual(found and found["@id"], expected, vex_path)

    def test_severity_totals_of_each_ref(self):
        failed = {"image": "q.io/z:1", "name": "q.io/z", "tag": "1", "error": "denied"}
        refs = [
            ref("main", image("q.io/a", "Critical", "Low"), image("q.io/b", "Low"), failed),
            ref("v1.0.0", failed),
        ]
        document = scan.findings_document(refs, "2026-01-01T00:00:00Z", "1.0.0")
        zero = dict.fromkeys(["Critical", "High", "Medium", "Low", "Negligible", "Unknown"], 0)
        self.assertEqual(
            document["severityTotals"],
            {"main": dict(zero, Critical=1, Low=2), "v1.0.0": zero},
        )
        self.assertIn("| 1 | 0 | 0 | 2 | 0 | 0 |", report.render(refs[0]))
        self.assertEqual(len(publish.checked(document)["findings"]), 1)


if __name__ == "__main__":
    unittest.main()
