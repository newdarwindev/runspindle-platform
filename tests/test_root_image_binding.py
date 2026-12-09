"""Fail closed on Root's exact-head image policy before guest reservation."""

import base64
import hashlib
import json
import unittest
from pathlib import Path

from tools import strix_pilot
from tools.runner_fleet.github_jobs import Route, RoutingError
from tools.runner_fleet.job_image_pin import verify_root_job_image


class RootImageBindingTest(unittest.TestCase):
    def setUp(self):
        self.pins = dict(strix_pilot.ROOT_VALIDATION_IMAGE_PINS)
        self.manifest = {
            "sha256": self.pins["sha256"],
            "source_sha": self.pins["source_sha"],
            "controller_sha256": self.pins["controller_sha256"],
            "recipe_sha256": self.pins["recipe_sha256"],
            "tool_closure_sha256": self.pins["tool_closure_sha256"],
        }
        self.policy = {
            "schema_version": 1,
            "image": dict(self.pins),
            "partitions": {
                "quality": ["scaffold"],
                "component": ["python-tests"],
                "rust": ["host-session-freshness"],
                "mutation_1": ["evidence-mutations"],
                "mutation_2": [],
                "mutation_3": [],
                "mutation_4": [],
            },
        }
        self.job_name = "validation / strix-linux-x64"

    def test_exact_root_policy_matches_selected_sealed_image(self):
        verify_root_job_image(
            self.policy,
            self.job_name,
            self.pins,
            self.manifest,
            strix_pilot.VALIDATION_IMAGE_SHA,
        )

    def test_selected_image_pins_match_the_existing_platform_policy(self):
        source_policy = json.loads(
            (Path(strix_pilot.__file__).resolve().parents[1] / "validation-partitions.json").read_text()
        )
        self.assertEqual(
            self.pins,
            source_policy["images"]["linux-x64"]["pins"],
        )

    def test_every_policy_pin_must_match_selected_image(self):
        for key in self.pins:
            with self.subTest(pin=key):
                policy = json.loads(json.dumps(self.policy))
                policy["image"][key] = "0" * (40 if key == "source_sha" else 64)
                with self.assertRaises(ValueError):
                    verify_root_job_image(
                        policy,
                        self.job_name,
                        self.pins,
                        self.manifest,
                        strix_pilot.VALIDATION_IMAGE_SHA,
                    )

    def test_manifest_digest_and_job_name_are_required(self):
        manifest = dict(self.manifest, sha256="0" * 64)
        with self.assertRaisesRegex(ValueError, "selected image manifest"):
            verify_root_job_image(
                self.policy,
                self.job_name,
                self.pins,
                manifest,
                strix_pilot.VALIDATION_IMAGE_SHA,
            )

    def test_schema_version_rejects_boolean(self):
        policy = json.loads(json.dumps(self.policy))
        policy["schema_version"] = True
        with self.assertRaisesRegex(ValueError, "invalid Root validation image policy"):
            verify_root_job_image(
                policy,
                self.job_name,
                self.pins,
                self.manifest,
                strix_pilot.VALIDATION_IMAGE_SHA,
            )
        with self.assertRaisesRegex(ValueError, "unsupported Root validation job"):
            verify_root_job_image(
                self.policy,
                "validation / unrelated",
                self.pins,
                self.manifest,
                strix_pilot.VALIDATION_IMAGE_SHA,
            )

    def test_boot_binding_reads_policy_from_exact_job_head(self):
        content = json.dumps(self.policy, separators=(",", ":")).encode()
        blob = hashlib.sha1(
            f"blob {len(content)}\0".encode() + content,
            usedforsecurity=False,
        ).hexdigest()
        route = Route(
            "newdarwindev/runspindle",
            1456485871,
            strix_pilot.ROOT_VALIDATION_WORKFLOW,
            "a" * 40,
        )
        head = "b" * 40
        calls = []

        def read_api(method, path):
            calls.append((method, path))
            return {
                "type": "file",
                "encoding": "base64",
                "path": "validation-partitions.json",
                "content": base64.b64encode(content).decode(),
                "size": len(content),
                "sha": blob,
            }

        strix_pilot.require_root_boot_binding(
            read_api,
            route,
            {"head_sha": head, "name": self.job_name},
            self.manifest,
            strix_pilot.VALIDATION_IMAGE_SHA,
        )
        self.assertEqual(
            calls,
            [(
                "GET",
                f"/repos/newdarwindev/runspindle/contents/validation-partitions.json?ref={head}",
            )],
        )

    def test_policy_mismatch_is_routing_error_before_reservation(self):
        policy = json.loads(json.dumps(self.policy))
        policy["image"]["quality_closure_sha256"] = "0" * 64
        content = json.dumps(policy, separators=(",", ":")).encode()
        blob = hashlib.sha1(
            f"blob {len(content)}\0".encode() + content,
            usedforsecurity=False,
        ).hexdigest()
        route = Route(
            "newdarwindev/runspindle",
            1456485871,
            strix_pilot.ROOT_VALIDATION_WORKFLOW,
            "a" * 40,
        )

        def read_api(method, path):
            return {
                "type": "file",
                "encoding": "base64",
                "path": "validation-partitions.json",
                "content": base64.b64encode(content).decode(),
                "size": len(content),
                "sha": blob,
            }

        with self.assertRaisesRegex(RoutingError, "policy differs"):
            strix_pilot.require_root_boot_binding(
                read_api,
                route,
                {"head_sha": "b" * 40, "name": self.job_name},
                self.manifest,
                strix_pilot.VALIDATION_IMAGE_SHA,
            )


if __name__ == "__main__":
    unittest.main()
