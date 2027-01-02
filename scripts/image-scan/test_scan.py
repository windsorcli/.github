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


def component(ref, type="container", digest=None):
    found = {"bom-ref": ref, "type": type, "name": f"q.io/{ref.split('@')[0]}", "version": "1"}
    if digest:
        found["hashes"] = [{"alg": "SHA-256", "content": digest}]
    return found


def bom(components, graph=None):
    document = {"components": components}
    if graph is not None:
        document["dependencies"] = [{"ref": k, "dependsOn": v} for k, v in graph.items()]
    return json.dumps(document)


def ref(name, *images, inherited=None):
    return {
        "ref": name,
        "commit": "abc",
        "bomDigest": "ab",
        "scanDate": "2026-01-01T00:00:00Z",
        "grypeVersion": "1.0.0",
        "dbBuilt": "2026-01-01T00:00:00Z",
        "images": list(images),
        "inherited": inherited or {"images": 0, "parents": []},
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
        document = (
            '{"components":[{"type":"application","name":"a"},'
            '{"type":"container","name":"docker.io/x/y","version":"1.0","hashes":[{"alg":"SHA-256","content":"ab"}]},'
            '{"type":"container","name":"q.io/z","version":"2.0"}]}'
        )
        images, inherited = scan.bom_images(document)
        self.assertEqual([i["image"] for i in images], ["docker.io/x/y:1.0@sha256:ab", "q.io/z:2.0"])
        self.assertEqual(inherited, {"images": 0, "parents": []})

    def test_the_images_of_a_parent_are_left_out(self):
        document = bom(
            [component("base", "data", "aa"), component("own"), component("theirs")],
            {"base": ["theirs"], "own": [], "theirs": []},
        )
        images, inherited = scan.bom_images(document)
        self.assertEqual([i["name"] for i in images], ["q.io/own"])
        self.assertEqual(
            inherited,
            {"images": 1, "parents": [{"name": "q.io/base", "tag": "1", "digest": "sha256:aa", "images": 1}]},
        )

    def test_the_images_of_a_parent_of_a_parent_are_left_out(self):
        document = bom(
            [component("base", "data"), component("root", "data"), component("own"), component("mid"), component("deep")],
            {"base": ["mid", "root"], "root": ["deep"]},
        )
        images, inherited = scan.bom_images(document)
        self.assertEqual([i["name"] for i in images], ["q.io/own"])
        self.assertEqual(inherited["images"], 2)
        self.assertEqual({p["name"]: p["images"] for p in inherited["parents"]}, {"q.io/base": 2, "q.io/root": 1})

    def test_a_shared_image_is_inherited_only_with_the_same_digest(self):
        # The CLI writes one component for each digest, so a second digest is a second component.
        document = bom(
            [component("base", "data"), component("same@aa", digest="aa"), component("other@bb", digest="bb"),
             component("other@cc", digest="cc")],
            {"base": ["same@aa", "other@bb"]},
        )
        images, inherited = scan.bom_images(document)
        self.assertEqual([i["image"] for i in images], ["q.io/other:1@sha256:cc"])
        self.assertEqual(inherited["images"], 2)

    def test_a_parent_without_a_graph_entry_is_an_error(self):
        components = [component("base", "data"), component("own")]
        for graph in (None, {}, {"own": []}):
            with self.assertRaises(scan.MissingGraph, msg=graph):
                scan.bom_images(bom(components, graph))

    def test_the_report_names_each_parent(self):
        parent = {"name": "q.io/base", "tag": "1", "digest": "sha256:aa", "images": 3}
        scanned = ref("main", inherited={"images": 3, "parents": [parent]})
        text = report.render(scanned)
        self.assertIn("left out because a parent blueprint has them: 3.", text)
        self.assertIn("| q.io/base | 1 | sha256:aa | 3 |", text)
        self.assertNotIn("Parent blueprints", report.render(ref("main", image("q.io/a", "Low"))))
        document = scan.findings_document([scanned], "2026-01-01T00:00:00Z", "1.0.0")
        self.assertEqual(document["inherited"], {"main": {"images": 3, "parents": [parent]}})
        self.assertEqual(publish.checked(document)["findings"], [])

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

    def run_main(self, document):
        def fake_run(command, **options):
            return mock.Mock(stdout='{"version":"1.0.0"}' if command[:2] == ["grype", "version"] else "")

        with tempfile.TemporaryDirectory() as out:
            with mock.patch.object(scan, "run", fake_run), mock.patch.object(scan, "resolve", return_value="abc"), \
                    mock.patch.object(scan, "read_bom", return_value=(document.encode(), None)), \
                    mock.patch.dict(os.environ, {"GITHUB_OUTPUT": ""}), mock.patch.object(scan, "log"):
                code = scan.main(["--refs", "main", "--out", out])
            with open(os.path.join(out, "findings.json"), encoding="utf-8") as handle:
                return code, json.load(handle)

    def test_a_blueprint_that_adds_no_image_gives_an_empty_report(self):
        document = bom([component("base", "data"), component("theirs")], {"base": ["theirs"]})
        code, result = self.run_main(document)
        self.assertEqual((code, result["findings"], result["notScanned"]), (0, [], []))
        self.assertEqual(result["inherited"]["main"]["images"], 1)
        self.assertEqual(publish.checked(result)["findings"], [])

    def test_a_bom_with_no_image_is_an_error(self):
        with self.assertRaisesRegex(SystemExit, "no container images"):
            self.run_main(bom([component("base", "data")], {"base": []}))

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
