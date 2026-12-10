"""Test Core auth image binding without enrolling a runner or touching a live image."""

import base64
import hashlib
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from tools import strix_pilot as pilot
from tools.runner_fleet.github_jobs import Route
from tools.runner_fleet.job_image_pin import ROOT_IMAGE_PINS, ROOT_PARTITIONS


class CoreAuthImageTests(TestCase):
    def setUp(self):
        self.core = Route("newdarwindev/runspindle-core", 1456479093, 417698608, "c" * 40)
        self.host = Route("newdarwindev/runspindle-host", 1456479612, 417698603, "d" * 40)
        self.head = "a" * 40
        self.pins = {name: "b" * (40 if name == "source_sha" else 64) for name in ROOT_IMAGE_PINS}
        self.policy = {
            "schema_version": 1,
            "image": self.pins.copy(),
            "partitions": dict.fromkeys(ROOT_PARTITIONS, []),
        }
        self.policy["partitions"]["mutation_2"] = ["authenticated-artifact-mutations"]
        self.manifest = self.pins.copy()
        self.image, _, _ = pilot.shared_validation_image(self.pins)
        self.manifest["candidate_path"] = str(self.image)

    def obj(self, policy=None):
        raw = json.dumps(self.policy if policy is None else policy, sort_keys=True).encode()
        return {
            "type": "file",
            "path": "validation-partitions.json",
            "encoding": "base64",
            "size": len(raw),
            "content": base64.b64encode(raw).decode(),
            "sha": hashlib.sha1(f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False).hexdigest(),
        }

    def job(self, name):
        return {"name": name, "head_sha": self.head, "labels": ["unchanged-test-label"]}

    def test_all_five_auth_jobs_reach_the_same_sealed_image_verifier(self):
        for n in range(1, 6):
            with self.subTest(shard=n):
                job = self.job(f"validation / auth_{n}")
                read = Mock(return_value=self.obj())
                with patch.object(pilot.fleet_backend.VerifiedImageReceipt, "verify") as verify:
                    proof = pilot.preflight_shared_validation_image(
                        read, self.core, job, self.manifest, self.image,
                        self.pins["sha256"], self.pins,
                    )
                verify.assert_called_once_with(self.image, self.pins["sha256"])
                read.assert_called_once_with(
                    "GET", f"/repos/newdarwindev/runspindle-core/contents/validation-partitions.json?ref={self.head}",
                )
                self.assertIs(proof, verify.return_value)
                self.assertEqual(job, self.job(f"validation / auth_{n}"))

    def test_other_repositories_and_unknown_names_are_rejected_before_fetch(self):
        for route, name in (
            (self.host, "validation / auth_2"),
            (self.core, "validation / auth_6"),
            (self.core, "validation / auth_02"),
            (self.core, "validation / auth_2 "),
        ):
            with self.subTest(repo=route.repository, name=name):
                read = Mock()
                with self.assertRaisesRegex(pilot.RoutingError, "unsupported shared image"):
                    pilot.read_ordinary_validation_policy(read, route, self.job(name))
                read.assert_not_called()

    def test_each_mismatched_manifest_pin_fails(self):
        for pin in sorted(self.pins):
            with self.subTest(pin=pin):
                manifest = self.manifest | {pin: "c" * len(self.pins[pin])}
                with self.assertRaisesRegex(pilot.RoutingError, "does not match its eight pins"):
                    pilot.require_ordinary_validation_binding(
                        Mock(return_value=self.obj()), self.core, self.job("validation / auth_2"),
                        manifest, self.pins["sha256"],
                    )

    def test_auth_does_not_infer_a_missing_mutation_contract_or_pin(self):
        variants = [
            self.policy | {"partitions": self.policy["partitions"] | {"mutation_2": []}},
            self.policy | {"image": {k: v for k, v in self.pins.items() if k != "source_sha"}},
            self.policy | {"schema_version": 2},
        ]
        for policy in variants:
            with self.subTest(policy_keys=tuple(policy)):
                with self.assertRaisesRegex(pilot.RoutingError, "unverified exact-head"):
                    pilot.read_ordinary_validation_policy(
                        Mock(return_value=self.obj(policy)), self.core, self.job("validation / auth_2"),
                    )

    def test_tampered_policy_blob_and_invalid_head_remain_rejected(self):
        with self.assertRaisesRegex(pilot.RoutingError, "unverified exact-head"):
            pilot.read_ordinary_validation_policy(
                Mock(return_value=self.obj() | {"sha": "f" * 40}),
                self.core, self.job("validation / auth_2"),
            )
        read = Mock()
        with self.assertRaisesRegex(pilot.RoutingError, "missing an exact head"):
            pilot.read_ordinary_validation_policy(
                read, self.core, self.job("validation / auth_2") | {"head_sha": "main"},
            )
        read.assert_not_called()

    def test_core_component_and_host_quality_keep_their_original_contracts(self):
        for route, job in ((self.core, "validation / component"), (self.host, "validation / quality")):
            with self.subTest(job=job):
                self.assertEqual(pilot.ordinary_image_contract_job(route, job), job)
                self.assertEqual(
                    pilot.require_ordinary_validation_binding(
                        Mock(return_value=self.obj()), route, self.job(job),
                        self.manifest, self.pins["sha256"],
                    ),
                    self.pins,
                )
