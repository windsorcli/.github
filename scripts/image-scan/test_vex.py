import datetime
import unittest

import vex

DIGEST = "sha256:" + "a" * 64


def document(**statement):
    base = {
        "vulnerability": {"name": "CVE-1", "aliases": ["GHSA-1"]},
        "products": [{"@id": f"docker.io/library/nginx@{DIGEST}"}],
        "status": "not_affected",
        "justification": "component_not_present",
        "impact_statement": "The module is not loaded.",
    }
    base.update(statement)
    return {
        "@context": "https://openvex.dev/ns/v0.2.0",
        "@id": "https://example.com/vex",
        "author": "team",
        "timestamp": "2026-01-01T00:00:00Z",
        "version": 1,
        "statements": [base],
    }


class ProductTest(unittest.TestCase):
    def test_accepted_forms(self):
        expected = ("docker.io/openebs/kubectl", DIGEST)
        for product in (
            f"docker.io/openebs/kubectl@{DIGEST}",
            f"docker.io/openebs/kubectl:1.0@{DIGEST}",
            f"pkg:oci/kubectl@{DIGEST}?repository_url=docker.io%2Fopenebs%2Fkubectl&tag=1.0",
            f"pkg:oci/kubectl@sha256%3A{'a' * 64}?repository_url=docker.io/openebs/kubectl",
            f"pkg:oci/kubectl@{DIGEST}?repository_url=docker.io%2Fopenebs",
        ):
            self.assertEqual(vex.image_product(product), expected, product)

    def test_refused_forms(self):
        for product in ("docker.io/openebs/kubectl:1.0", DIGEST, f"pkg:oci/kubectl@{DIGEST}", "pkg:deb/debian/git"):
            self.assertIsNone(vex.image_product(product), product)

    def test_grype_copy_drops_the_tag_qualifier(self):
        source = document(products=[{"@id": f"pkg:oci/nginx@{DIGEST}?repository_url=docker.io%2Flibrary%2Fnginx&tag=1"}])
        copy = vex.for_grype(source)
        self.assertEqual(
            copy["statements"][0]["products"][0]["@id"],
            f"pkg:oci/nginx@{DIGEST}?repository_url=docker.io/library/nginx",
        )
        self.assertIn("tag=1", source["statements"][0]["products"][0]["@id"])


class ValidateTest(unittest.TestCase):
    def test_valid(self):
        vex.validate(document())

    def test_invalid(self):
        for change in (
            {"justification": "because"},
            {"impact_statement": ""},
            {"status": "ignored"},
            {"products": []},
            {"products": [{"@id": "docker.io/library/nginx:1"}]},
            {"vulnerability": {}},
            {"status": "affected"},
            {"timestamp": "yesterday"},
        ):
            with self.assertRaises(vex.InvalidVex, msg=change):
                vex.validate(document(**change))
        for broken in ([], {}, dict(document(), version="1"), dict(document(), statements=None)):
            with self.assertRaises(vex.InvalidVex):
                vex.validate(broken)


class ReportTest(unittest.TestCase):
    def test_reason_follows_alias_and_digest(self):
        finding = {"id": "GHSA-1", "aliases": []}
        repository = "docker.io/library/nginx"
        found = vex.reason(document(), finding, repository, DIGEST)
        self.assertEqual(found, {"justification": "component_not_present", "impact": "The module is not loaded."})
        self.assertEqual(vex.reason(document(), finding, repository, "sha256:" + "b" * 64)["impact"], "")

    def test_stale_after_six_months(self):
        now = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)
        self.assertEqual(len(vex.stale(document(), now)), 1)
        self.assertEqual(vex.stale(document(last_updated="2026-11-01T00:00:00Z"), now), [])


if __name__ == "__main__":
    unittest.main()
