import unittest

import scan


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


if __name__ == "__main__":
    unittest.main()
