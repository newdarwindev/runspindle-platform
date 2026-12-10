"""Test Core auth image binding without enrolling a runner or touching a live image."""

import base64
import hashlib
import json
from argparse import Namespace
from contextlib import ExitStack, nullcontext
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from tools import strix_pilot as pilot
from tools.runner_fleet import backend, host_helper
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

    def drive_worker_to_reservation(self, job_name, manifest):
        job = self.job(job_name) | {"id": 42}
        state = SimpleNamespace(lock=nullcontext, active=Mock(return_value=[]), db=Mock())
        fleet = ModuleType("runner_fleet")
        fleet.host_helper = SimpleNamespace(run=Mock())
        support = ModuleType("runner_fleet.single_probe")
        support.STATE_DIRECTORY = Path("/synthetic-state-must-not-be-touched")
        for name in (
            "IsolatedMetadata", "manager_stopped", "validate_state_directory",
            "verify_guest_lifetime", "verify_host_lifetime_policy",
        ):
            setattr(support, name, Mock())
        backing = 100 * pilot.GIB
        route = self.core

        class ReservationBoundary(Exception):
            pass

        with ExitStack() as stack:
            stack.enter_context(patch.dict(sys.modules, {
                "runner_fleet": fleet,
                "tools.runner_fleet.storage_identity": SimpleNamespace(storage_identity=Mock()),
                "runner_fleet.single_probe": support,
                "runner_fleet.state": SimpleNamespace(State=Mock(return_value=state)),
            }))
            stack.enter_context(patch.object(sys, "path", sys.path.copy()))
            def use(name, **kw):
                return stack.enter_context(patch.object(pilot, name, **kw))
            use("SUPPORT", new=Path("/synthetic-support"))
            for name in ("third_ordinary_slot_enabled", "light_slot_enabled", "mixed_slots_enabled"):
                use(name, return_value=False)
            stack.enter_context(patch.object(pilot.socket, "gethostname", return_value="kali-strix1"))
            stack.enter_context(patch.object(pilot.subprocess, "check_output", side_effect=[pilot.SUPPORT_SHA, ""]))
            stack.enter_context(patch.object(host_helper, "run"))
            stack.enter_context(patch.object(host_helper, "verify_network"))
            stack.enter_context(patch.object(backend, "helper"))
            use("reconcile_stopped_direct", return_value=set())
            use("verify_owned_runners")
            use("admission_budget", return_value=(
                {"pool_free": backing, "filesystem_free": backing, "available_memory": backing}, 0,
            ))
            use("queued_jobs", return_value=(SimpleNamespace(workflow_blob="c" * 40), [job]))
            read = use("api", return_value=self.obj())
            use("read_trusted_validation_manifest", return_value=json.dumps(manifest).encode())
            verify = stack.enter_context(patch.object(pilot.fleet_backend.VerifiedImageReceipt, "verify"))
            coordinate = use("require_root_image_maintenance_coordination")
            reserve = use("reserve_direct_job", side_effect=ReservationBoundary)
            args = Namespace(lane="direct", route=route, run_id=40, job_id=42)
            if manifest == self.manifest:
                with self.assertRaises(ReservationBoundary):
                    pilot.run(args)
                wanted = ("GET", f"/repos/newdarwindev/runspindle-core/contents/validation-partitions.json?ref={self.head}")
                self.assertEqual([received.args for received in read.call_args_list], [wanted, wanted])
                verify.assert_called_once_with(self.image, self.pins["sha256"])
                verify.return_value.check_identity.assert_called_once_with()
                coordinate.assert_called_once_with(state, self.image, self.pins["sha256"])
                reserve.assert_called_once()
                self.assertEqual(reserve.call_args.args[1], job | {"repository": "runspindle-core"})
                self.assertIs(reserve.call_args.args[-1], verify.return_value)
            else:
                with self.assertRaisesRegex(pilot.RoutingError, "sealed image manifest differs"):
                    pilot.run(args)
                self.assertEqual(read.call_count, 1)
                verify.assert_not_called()
                coordinate.assert_not_called()
                reserve.assert_not_called()

    def test_worker_all_five_exact_auth_jobs_reach_reservation_without_renaming(self):
        for n in range(1, 6):
            with self.subTest(shard=n):
                self.drive_worker_to_reservation(f"validation / auth_{n}", self.manifest)

    def test_worker_rejects_every_wrong_pin_before_reservation(self):
        for key, value in self.pins.items():
            with self.subTest(pin=key):
                self.drive_worker_to_reservation(
                    "validation / auth_2", self.manifest | {key: "d" * len(value)},
                )
