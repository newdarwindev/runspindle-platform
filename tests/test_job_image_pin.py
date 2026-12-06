import copy
import unittest

from tools.runner_fleet.job_image_pin import verify_platform_job_image


class PlatformJobImageTests(unittest.TestCase):
    def setUp(self):
        self.manifest = dict(sha256="a" * 64, source_sha="b" * 40,
                             controller_sha256="c" * 64, recipe_sha256="d" * 64,
                             tool_closure_sha256="e" * 64)
        row = dict(platform="linux/amd64", qualification="pinned", image="linux-x64")
        self.policy = {"contracts": {"quality": row}, "aggregate_contract": dict(row),
                       "images": {"linux-x64": {"platform": "linux/amd64", "pins": self.manifest}}}

    def test_both_contract_forms_bind_same_sealed_image(self):
        for name in ("validation / quality", "validation / strix-linux-x64"):
            with self.subTest(name=name):
                verify_platform_job_image(self.policy, name, self.manifest, self.manifest["sha256"])

    def test_all_mismatches_listed_without_digest_disclosure(self):
        wrong = dict(self.manifest, sha256="f" * 64, source_sha="0" * 40,
                     controller_sha256="1" * 64, recipe_sha256="2" * 64)
        with self.assertRaises(ValueError) as error:
            verify_platform_job_image(self.policy, "validation / quality", wrong, wrong["sha256"])
        message = str(error.exception)
        self.assertIn("sha256, source_sha, controller_sha256, recipe_sha256", message)
        self.assertNotIn("tool_closure", message)
        self.assertNotIn("f" * 64, message)

    def test_selected_path_digest_cannot_diverge_from_manifest(self):
        with self.assertRaisesRegex(ValueError, "selected_image_sha256"):
            verify_platform_job_image(self.policy, "validation / quality", self.manifest, "1" * 64)

    def test_missing_or_unreviewed_contract_fails_closed(self):
        for name in ("other / quality", "validation / missing"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                verify_platform_job_image(self.policy, name, self.manifest, self.manifest["sha256"])
        other = copy.deepcopy(self.policy)
        other["contracts"]["quality"]["qualification"] = "isolated"
        with self.assertRaises(ValueError):
            verify_platform_job_image(other, "validation / quality", self.manifest, self.manifest["sha256"])
