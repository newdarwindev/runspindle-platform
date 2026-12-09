"""Fail closed on Root's exact-head image policy before guest reservation."""

import base64
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import strix_pilot
from tools.runner_fleet import backend as fleet_backend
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
            "quality_closure_sha256": self.pins["quality_closure_sha256"],
            "rust_closure_sha256": self.pins["rust_closure_sha256"],
            "builder_archive_sha256": self.pins["builder_archive_sha256"],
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
        self.route = Route(
            "newdarwindev/runspindle",
            1456485871,
            strix_pilot.ROOT_VALIDATION_WORKFLOW,
            "a" * 40,
        )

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

    def _fixture_contract(self, image_bytes):
        """Synthetic disposable bytes exercise ordering, not production provenance."""
        pins = dict(self.pins)
        pins["sha256"] = hashlib.sha256(image_bytes).hexdigest()
        policy = json.loads(json.dumps(self.policy))
        policy["image"] = dict(pins)
        manifest = dict(self.manifest, sha256=pins["sha256"])
        content = json.dumps(policy, separators=(",", ":")).encode()
        blob = hashlib.sha1(
            f"blob {len(content)}\0".encode() + content,
            usedforsecurity=False,
        ).hexdigest()

        def read_api(method, path):
            return {
                "type": "file",
                "encoding": "base64",
                "path": "validation-partitions.json",
                "content": base64.b64encode(content).decode(),
                "size": len(content),
                "sha": blob,
            }

        return pins, policy, manifest, read_api

    def _sealed_fixture(self, path, content):
        path.write_bytes(content)
        path.chmod(0o400)

    def test_dispatch_order_preflights_bytes_then_reserves_then_creates(self):
        events = []
        content = b"synthetic disposable qcow2 fixture"
        pins, _, manifest, _ = self._fixture_contract(content)
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "fixture.qcow2"
            self._sealed_fixture(image, content)
            verify = fleet_backend.VerifiedImageReceipt.verify

            def verify_spy(*args, **kwargs):
                events.append("image-verify")
                return verify(*args, **kwargs)

            def read_api(method, path):
                events.append("policy")
                return self._fixture_contract(content)[3](method, path)

            state = mock.Mock()
            resource = {"id": "synthetic", "slot": 0, "details": {"image_sha256": pins["sha256"]}}
            state.reserve.side_effect = lambda *args, **kwargs: events.append("reserve") or resource
            machine = mock.Mock()
            machine.create.side_effect = lambda *args, **kwargs: events.append("create")
            with (
                mock.patch.object(
                    strix_pilot,
                    "ROOT_VALIDATION_IMAGE_PINS",
                    pins,
                ),
                mock.patch.object(
                    fleet_backend.VerifiedImageReceipt,
                    "verify",
                    side_effect=verify_spy,
                ),
            ):
                receipt = strix_pilot.preflight_root_image(
                    read_api,
                    self.route,
                    {"head_sha": "b" * 40, "name": self.job_name},
                    manifest,
                    image,
                    pins["sha256"],
                )
                reserved = strix_pilot.reserve_direct_job(
                    state,
                    {"id": 1},
                    {"image_sha256": pins["sha256"]},
                    {},
                    receipt,
                )
                strix_pilot.create_direct_guest(
                    machine,
                    reserved,
                    image_receipt=receipt,
                )
            self.assertEqual(events, ["policy", "image-verify", "reserve", "create"])
            state.reserve.assert_called_once()
            machine.create.assert_called_once()

    def test_missing_closure_evidence_blocks_before_reserve_or_create(self):
        content = b"synthetic disposable qcow2 fixture"
        pins, _, manifest, read_api = self._fixture_contract(content)
        manifest.pop("quality_closure_sha256")
        state, machine = mock.Mock(), mock.Mock()
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "fixture.qcow2"
            self._sealed_fixture(image, content)
            with mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE_PINS", pins):
                with self.assertRaisesRegex(RoutingError, "selected image manifest differs"):
                    receipt = strix_pilot.preflight_root_image(
                        read_api,
                        self.route,
                        {"head_sha": "b" * 40, "name": self.job_name},
                        manifest,
                        image,
                        pins["sha256"],
                    )
                    strix_pilot.reserve_direct_job(state, {}, {}, {}, receipt)
                    strix_pilot.create_direct_guest(machine, {}, image_receipt=receipt)
        state.reserve.assert_not_called()
        machine.create.assert_not_called()

    def test_empty_corrupt_and_wrong_images_block_before_reserve_or_create(self):
        valid = b"synthetic disposable qcow2 fixture"
        wrong = b"different bytes"
        pins, _, manifest, read_api = self._fixture_contract(valid)
        state, machine = mock.Mock(), mock.Mock()
        for name, content in (("empty", b""), ("corrupt", wrong)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                image = Path(directory) / "fixture.qcow2"
                self._sealed_fixture(image, content)
                with mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE_PINS", pins):
                    with self.assertRaises(RoutingError):
                        receipt = strix_pilot.preflight_root_image(
                            read_api,
                            self.route,
                            {"head_sha": "b" * 40, "name": self.job_name},
                            manifest,
                            image,
                            pins["sha256"],
                        )
                        strix_pilot.reserve_direct_job(state, {}, {}, {}, receipt)
                        strix_pilot.create_direct_guest(machine, {}, image_receipt=receipt)
        state.reserve.assert_not_called()
        machine.create.assert_not_called()

    def test_replaced_image_is_rejected_before_reservation_and_before_guest_create(self):
        content = b"synthetic disposable qcow2 fixture"
        pins, _, manifest, read_api = self._fixture_contract(content)
        state, machine = mock.Mock(), mock.Mock()
        resource = {"id": "synthetic", "slot": 0, "details": {"image_sha256": pins["sha256"]}}
        state.reserve.return_value = resource
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "fixture.qcow2"
            replacement = Path(directory) / "replacement.qcow2"
            self._sealed_fixture(image, content)
            with mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE_PINS", pins):
                receipt = strix_pilot.preflight_root_image(
                    read_api,
                    self.route,
                    {"head_sha": "b" * 40, "name": self.job_name},
                    manifest,
                    image,
                    pins["sha256"],
                )
                self._sealed_fixture(replacement, content)
                replacement.replace(image)
                with self.assertRaisesRegex(ValueError, "identity changed"):
                    strix_pilot.reserve_direct_job(state, {}, {}, {}, receipt)
                state.reserve.assert_not_called()

                # A replacement after reservation still fails before backend create.
                image.unlink()
                self._sealed_fixture(image, content)
                receipt = fleet_backend.VerifiedImageReceipt.verify(
                    image,
                    pins["sha256"],
                    owner_uid=os.geteuid(),
                )
                reserved = strix_pilot.reserve_direct_job(state, {}, {}, {}, receipt)
                self._sealed_fixture(replacement, b"tampered")
                replacement.replace(image)
                with self.assertRaises(ValueError):
                    strix_pilot.create_direct_guest(machine, reserved, image_receipt=receipt)
                machine.create.assert_not_called()

    def test_backend_rehashes_receipt_before_any_boot_state_or_guest_side_effect(self):
        content = b"synthetic disposable qcow2 fixture"
        pins, _, _, _ = self._fixture_contract(content)
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "fixture.qcow2"
            replacement = Path(directory) / "replacement.qcow2"
            self._sealed_fixture(image, content)
            receipt = fleet_backend.VerifiedImageReceipt.verify(
                image,
                pins["sha256"],
                owner_uid=os.geteuid(),
            )
            self._sealed_fixture(replacement, b"changed fixture bytes")
            replacement.replace(image)
            state = mock.Mock()
            machine = fleet_backend.Backend(state, image)
            resource = {
                "id": "synthetic",
                "slot": 0,
                "details": {"image_sha256": pins["sha256"]},
            }
            with self.assertRaises(ValueError):
                machine.create(
                    resource,
                    network_mode="verify",
                    image_receipt=receipt,
                )
            state.update.assert_not_called()

    def test_backend_discards_owned_overlay_and_seed_if_image_changes_before_start(self):
        content = b"synthetic disposable qcow2 fixture"
        pins, _, _, _ = self._fixture_contract(content)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fleet_root = root / "fleet"
            slot = fleet_root / "slots" / "0"
            slot.mkdir(parents=True)
            image = root / "fixture.qcow2"
            replacement = root / "replacement.qcow2"
            self._sealed_fixture(image, content)
            state_dir = root / "state"
            state_dir.mkdir()
            (state_dir / "candidate.json").write_text(
                json.dumps(
                    {
                        "candidate_path": str(image),
                        "sha256": pins["sha256"],
                        "source_sha": pins["source_sha"],
                        "controller_sha256": pins["controller_sha256"],
                        "recipe_sha256": pins["recipe_sha256"],
                        "tool_closure_sha256": pins["tool_closure_sha256"],
                    }
                )
            )
            receipt = fleet_backend.VerifiedImageReceipt.verify(
                image,
                pins["sha256"],
                owner_uid=os.geteuid(),
            )
            state = mock.Mock()
            state.directory = state_dir
            machine = fleet_backend.Backend(state, image)
            events = []

            def execute_spy(argv, **kwargs):
                del kwargs
                events.append(argv[0])
                if argv[0] == "ssh-keygen":
                    Path(argv[-1] + ".pub").write_text("ssh-ed25519 fixture")
                elif argv[0] == "qemu-img":
                    Path(argv[-2]).write_bytes(b"synthetic overlay")
                    self._sealed_fixture(replacement, b"replacement bytes")
                    replacement.replace(image)
                elif argv[0] == "cloud-localds":
                    Path(argv[2]).write_bytes(b"synthetic seed")
                return mock.Mock(returncode=0)

            def helper_spy(command, *args):
                events.append("helper:" + command)
                if command == "observe":
                    return {"ActiveState": "inactive"}
                return None

            with (
                mock.patch.object(fleet_backend, "ROOT", fleet_root),
                mock.patch.object(fleet_backend, "execute", side_effect=execute_spy),
                mock.patch.object(fleet_backend, "helper", side_effect=helper_spy),
            ):
                with self.assertRaisesRegex(RuntimeError, "changed before guest start"):
                    machine.create(
                        {
                            "id": "synthetic",
                            "slot": 0,
                            "details": {"image_sha256": pins["sha256"]},
                        },
                        network_mode="verify",
                        image_receipt=receipt,
                    )
            self.assertNotIn("helper:start", events)
            self.assertFalse((slot / "disk.qcow2").exists())
            self.assertFalse((slot / "seed.iso").exists())

    def test_non_root_routes_do_not_run_root_preflight(self):
        for route in (
            Route(
                strix_pilot.PLATFORM_REPOSITORY,
                1456482803,
                strix_pilot.PLATFORM_VALIDATION_WORKFLOW,
                "a" * 40,
            ),
            Route(
                "newdarwindev/runspindle-tether",
                1456484851,
                strix_pilot.VALIDATION_WORKFLOWS["newdarwindev/runspindle-tether"],
                "a" * 40,
            ),
        ):
            with self.subTest(repository=route.repository):
                api = mock.Mock(side_effect=AssertionError("unexpected policy lookup"))
                self.assertIsNone(
                    strix_pilot.preflight_root_image(
                        api,
                        route,
                        {},
                        {},
                        Path("/does/not/exist"),
                        "0" * 64,
                    )
                )
                api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
