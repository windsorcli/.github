import unittest

import registry


class RegistryTest(unittest.TestCase):
    def test_split_repository(self):
        for repository, expected in (
            ("docker.io/openebs/kubectl", ("registry-1.docker.io", "openebs/kubectl")),
            ("docker.io/nginx", ("registry-1.docker.io", "library/nginx")),
            ("openebs/kubectl", ("registry-1.docker.io", "openebs/kubectl")),
            ("registry.k8s.io/coredns/coredns", ("registry.k8s.io", "coredns/coredns")),
        ):
            self.assertEqual(registry.split_repository(repository), expected)

    def test_newest_patch_and_newest_release(self):
        tags = ["1.2.3", "1.2.4", "1.2.9", "1.3.0", "2.0.1", "2.1.0-rc.1", "latest", "1.2"]
        self.assertEqual(registry.newer_tags("1.2.3", tags), ["1.2.9", "2.0.1"])

    def test_keeps_prefix_and_suffix_form(self):
        tags = ["v1.2.4", "1.2.5-alpine3.20", "1.2.4", "1.2.6-debian"]
        self.assertEqual(registry.newer_tags("1.2.3-alpine3.19", tags), ["1.2.5-alpine3.20"])
        self.assertEqual(registry.newer_tags("v1.2.3", tags), ["v1.2.4"])

    def test_one_tag_when_both_are_the_same(self):
        self.assertEqual(registry.newer_tags("1.2.3", ["1.2.4"]), ["1.2.4"])

    def test_date_tags_and_tags_without_a_version(self):
        self.assertEqual(registry.newer_tags("1.2.3", ["2025.1.1"]), [])
        self.assertEqual(registry.newer_tags("latest", ["1.0.0"]), [])


if __name__ == "__main__":
    unittest.main()
