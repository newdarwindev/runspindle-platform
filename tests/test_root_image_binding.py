"""Fail closed on Root's exact-head image policy before guest reservation."""

import base64
from contextlib import ExitStack, nullcontext, redirect_stdout
import hashlib
import importlib
import io
import json
import os
import struct
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from pathlib import Path
from unittest import mock

from tools import strix_pilot
from tools.runner_fleet import backend as fleet_backend
from tools.runner_fleet.github_jobs import (
    Attempt, Route, RoutingError, STATUSLINE_REPOSITORY_ID,
    STATUSLINE_WORKFLOW_ID, STATUSLINE_WORKFLOW_BLOB,
)
from tools.runner_fleet.job_image_pin import verify_root_job_image


class RootImageBindingTest(unittest.TestCase):
    def setUp(self):
        self.pins = dict(strix_pilot.ROOT_VALIDATION_IMAGE_PINS)
        self.manifest = {
            "sha256": self.pins["sha256"],
            "candidate_path": str(strix_pilot.ROOT_VALIDATION_IMAGE),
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

        with self.assertRaisesRegex(RoutingError, "exact-head validation image"):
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

    def _run_root_dispatch(
        self,
        expected_bytes,
        *,
        image_bytes=None,
        missing_manifest_field=None,
        verifier="test",
        replace_after_verify=False,
        coordination=True,
    ):
        """Run the real dispatcher with only host/GitHub boundaries mocked."""
        image_bytes = expected_bytes if image_bytes is None else image_bytes
        pins, policy, manifest, _ = self._fixture_contract(expected_bytes)
        if missing_manifest_field:
            manifest.pop(missing_manifest_field, None)
        events = []
        captured = {}
        outcome = None
        production_verify = fleet_backend.VerifiedImageReceipt.verify
        maintenance_gate = strix_pilot.require_root_image_maintenance_coordination
        direct_helper = __import__("tools.runner_fleet.host_helper", fromlist=["verify_network"])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image = root / f"sha256-{pins['sha256']}.qcow2"
            self._sealed_fixture(image, image_bytes)
            manifest["candidate_path"] = str(image)
            state_dir = root / "state"
            state_dir.mkdir()
            (state_dir / "resources").mkdir()
            (state_dir / "root-image.json").write_text(json.dumps(manifest))
            slot_dir = root / "slot"
            slot_dir.mkdir()
            policy_content = json.dumps(policy, separators=(",", ":")).encode()
            policy_blob = hashlib.sha1(
                f"blob {len(policy_content)}\0".encode() + policy_content,
                usedforsecurity=False,
            ).hexdigest()

            def api(method, path):
                events.append("policy")
                return {
                    "type": "file",
                    "encoding": "base64",
                    "path": "validation-partitions.json",
                    "content": base64.b64encode(policy_content).decode(),
                    "size": len(policy_content),
                    "sha": policy_blob,
                }

            head = "b" * 40
            job = {
                "id": 789,
                "head_sha": head,
                "name": self.job_name,
                "labels": ["runspindle-strix-direct-720-1-validation"],
                "run_id": 720,
                "run_attempt": 1,
            }
            attempt = Attempt(self.route, 720, 1, head, self.route.workflow_blob)

            class FakeState:
                def __init__(self, directory):
                    self.directory = directory
                    self.db = mock.Mock()

                def lock(self):
                    return nullcontext()

                def active(self):
                    return []

                def reserve(self, requested, *, details, **kwargs):
                    events.append("reserve")
                    resource = {
                        "id": "test-resource",
                        "slot": 0,
                        "runner_name": "runspindle-fleet-test",
                        "repository": "runspindle",
                        "requested_job": requested["id"],
                        "details": details,
                    }
                    captured["resource"] = resource
                    return resource

                def update(self, *args, **kwargs):
                    return None

            class FakeMachine:
                def __init__(self, metadata, selected_image):
                    self.selected_image = selected_image

                def create(self, resource, **kwargs):
                    events.append("create")
                    captured["create_kwargs"] = kwargs
                    raise RuntimeError("stop after dispatcher create call")

                def slot(self, resource):
                    return slot_dir

            runner_pkg = ModuleType("runner_fleet")
            runner_pkg.__path__ = []
            runner_pkg.backend = fleet_backend
            installed_host_helper = ModuleType("runner_fleet.host_helper")
            installed_host_helper.run = lambda *args, **kwargs: None
            runner_pkg.host_helper = installed_host_helper
            single_probe = ModuleType("runner_fleet.single_probe")
            single_probe.IsolatedMetadata = lambda state, path: object()
            single_probe.STATE_DIRECTORY = state_dir
            single_probe.manager_stopped = lambda: None
            single_probe.verify_deployed_guard = lambda: events.append("deployed-guard")
            single_probe.verify_host_lifetime_policy = lambda: events.append("host-lifetime")
            single_probe.validate_state_directory = lambda path: None
            single_probe.verify_guest_lifetime = lambda slot: None
            state_module = ModuleType("runner_fleet.state")
            state_module.State = FakeState

            def installed_helper(command, *args):
                if command == "observe":
                    return {"ActiveState": "inactive", "MainPID": 0}
                return None

            def verify_spy(path, sha):
                events.append("image-verify")
                if verifier == "production":
                    return production_verify(path, sha)
                receipt = fleet_backend.VerifiedImageReceipt._verify_for_test(
                    path,
                    sha,
                    owner_uid=os.geteuid(),
                )
                if replace_after_verify:
                    replacement = root / "replacement.qcow2"
                    self._sealed_fixture(replacement, b"replacement bytes")
                    replacement.replace(image)
                return receipt

            budget = {
                "pool_free": 10**12,
                "filesystem_free": 10**12,
                "filesystem_paths_free": 10**12,
                "pool_metadata_percent": 1.0,
                "available_memory": 10**12,
                "root_free": 10**12,
            }
            args = SimpleNamespace(
                lane="direct",
                route=self.route,
                run_id=720,
                job_id=789,
                name=None,
            )
            with ExitStack() as stack:
                stack.enter_context(
                    mock.patch.dict(
                        sys.modules,
                        {
                            "runner_fleet": runner_pkg,
                            "runner_fleet.backend": fleet_backend,
                            "runner_fleet.host_helper": installed_host_helper,
                            "runner_fleet.single_probe": single_probe,
                            "runner_fleet.state": state_module,
                        },
                    )
                )
                stack.enter_context(mock.patch.object(sys, "path", list(sys.path)))
                patches = (
                    (strix_pilot.socket, "gethostname", lambda: "kali-strix1"),
                    (strix_pilot, "third_ordinary_slot_enabled", lambda: False),
                    (strix_pilot, "light_slot_enabled", lambda: False),
                    (strix_pilot, "mixed_slots_enabled", lambda: False),
                    (strix_pilot, "enabled_flag", lambda path: False),
                    (strix_pilot.subprocess, "check_output", lambda argv, **kw: (
                        f"{strix_pilot.SUPPORT_SHA}\n"
                        if argv[-2] == "rev-parse" else ""
                    )),
                    (strix_pilot, "api", api),
                    (strix_pilot, "queued_jobs", lambda *a, **kw: (attempt, [job])),
                    (strix_pilot, "ROOT_VALIDATION_IMAGE_PINS", pins),
                    (strix_pilot, "ROOT_VALIDATION_IMAGE", image),
                    (strix_pilot, "pinned_job_image", lambda route, selected_pins=None: (image, pins["sha256"], image.with_name("root-image.json"))),
                    (strix_pilot, "read_trusted_validation_manifest", lambda path: json.dumps(manifest).encode()),
                    (strix_pilot, "verify_root_ordinary_trio", lambda: events.append("ordinary-trio")),
                    (strix_pilot, "guest_disk_plan", lambda *a, **kw: (24, 0)),
                    (strix_pilot, "admission_budget", lambda *a, **kw: (budget, 0)),
                    (strix_pilot, "verify_owned_runners", lambda *a, **kw: None),
                    (strix_pilot, "prepared_demo_job", lambda *a, **kw: False),
                    (strix_pilot, "reconcile_stopped_direct", lambda *a, **kw: set()),
                    (strix_pilot, "remove_owned_runner", lambda *a, **kw: None),
                    (strix_pilot, "PreparationDeferral", lambda: SimpleNamespace(poll=lambda *a: None)),
                    (fleet_backend, "helper", installed_helper),
                    (fleet_backend, "Backend", FakeMachine),
                    (fleet_backend.VerifiedImageReceipt, "verify", verify_spy),
                    (strix_pilot, "require_root_image_maintenance_coordination", lambda *args: events.append("interlock") if coordination else maintenance_gate(*args)),
                    (direct_helper, "verify_network", lambda: None),
                    (direct_helper, "run", lambda *a, **kw: None),
                )
                for target, name, value in patches:
                    stack.enter_context(mock.patch.object(target, name, value))
                if verifier == "production":
                    # Isolate the file-owner assertion from this user-owned temp parent.
                    stack.enter_context(
                        mock.patch.object(
                            fleet_backend.VerifiedImageReceipt,
                            "_check_path_security",
                            lambda path: None,
                        )
                    )
                with redirect_stdout(io.StringIO()):
                    try:
                        outcome = strix_pilot.run(args)
                    except Exception as error:
                        outcome = error
        return events, outcome, captured

    def test_dispatch_order_preflights_bytes_then_reserves_then_creates(self):
        events = []
        content = b"synthetic disposable qcow2 fixture"
        pins, _, manifest, _ = self._fixture_contract(content)
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / f"sha256-{pins['sha256']}.qcow2"
            self._sealed_fixture(image, content)
            manifest["candidate_path"] = str(image)
            verify = lambda path, sha: fleet_backend.VerifiedImageReceipt._verify_for_test(
                path,
                sha,
                owner_uid=os.geteuid(),
            )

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
                    strix_pilot,
                    "shared_validation_image",
                    return_value=(image, pins["sha256"], image.with_name(
                        f"sha256-{pins['sha256']}.manifest.json"
                    )),
                ),
                mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE", image),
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
            self.assertEqual(events, ["policy", "policy", "image-verify", "reserve", "create"])
            state.reserve.assert_called_once()
            machine.create.assert_called_once()

    def test_actual_dispatcher_preflight_order_and_fail_closed_paths(self):
        content = b"synthetic disposable qcow2 fixture"
        events, outcome, captured = self._run_root_dispatch(content)
        self.assertEqual(
            events,
            [
                "ordinary-trio",
                "deployed-guard",
                "host-lifetime",
                "policy",
                "policy",
                "image-verify",
                "interlock",
                "reserve",
                "create",
            ],
        )
        self.assertEqual(outcome, 2)
        self.assertIn("image_receipt", captured["create_kwargs"])

        for label, kwargs in (
            ("empty", {"image_bytes": b""}),
            ("corrupt", {"image_bytes": b"corrupt"}),
            ("missing closure", {"missing_manifest_field": "quality_closure_sha256"}),
            ("replaced after verification", {"replace_after_verify": True}),
        ):
            with self.subTest(label=label):
                events, outcome, _ = self._run_root_dispatch(content, **kwargs)
                self.assertIsInstance(outcome, (RoutingError, ValueError))
                self.assertNotIn("reserve", events)
                self.assertNotIn("create", events)

    def test_actual_dispatcher_stops_before_reservation_without_shared_interlock(self):
        events, outcome, _ = self._run_root_dispatch(
            b"synthetic disposable qcow2 fixture", coordination=False
        )
        self.assertIsInstance(outcome, RoutingError)
        self.assertIn("shared image maintenance coordination", str(outcome))
        self.assertEqual(events[-2:], ["policy", "image-verify"])
        self.assertNotIn("reserve", events)
        self.assertNotIn("create", events)

    def test_root_route_uses_only_full_digest_image_and_trusted_manifest(self):
        image, image_sha, manifest = strix_pilot.pinned_job_image(self.route, self.pins)
        self.assertEqual(image, strix_pilot.ROOT_VALIDATION_IMAGE)
        self.assertEqual(image_sha, self.pins["sha256"])
        self.assertEqual(manifest, strix_pilot.ROOT_VALIDATION_MANIFEST)
        self.assertIn(image_sha, image.name)
        self.assertNotEqual(image, strix_pilot.VALIDATION_IMAGE)
        self.assertNotEqual(image, strix_pilot.IMAGE)
        wrong_root_workflow = Route(
            self.route.repository, 1456485871, self.route.workflow_id + 1, "a" * 40
        )
        with self.assertRaisesRegex(RoutingError, "unsupported ordinary validation workflow"):
            strix_pilot.pinned_job_image(wrong_root_workflow)

    def test_non_root_routes_keep_existing_image_selection(self):
        platform = Route(strix_pilot.PLATFORM_REPOSITORY, 1456482803,
                         strix_pilot.PLATFORM_VALIDATION_WORKFLOW, "a" * 40)
        tether = Route("newdarwindev/runspindle-tether", 1456484851,
                       strix_pilot.ORDINARY_IMAGE_WORKFLOWS["newdarwindev/runspindle-tether"],
                       "a" * 40)
        statusline = Route(strix_pilot.STATUSLINE_REPOSITORY,
                           STATUSLINE_REPOSITORY_ID, STATUSLINE_WORKFLOW_ID,
                           STATUSLINE_WORKFLOW_BLOB)
        self.assertEqual(
            strix_pilot.pinned_job_image(platform, self.pins),
            strix_pilot.shared_validation_image(self.pins),
        )
        self.assertEqual(
            strix_pilot.pinned_job_image(tether, self.pins),
            strix_pilot.shared_validation_image(self.pins),
        )
        self.assertEqual(strix_pilot.pinned_job_image(statusline),
                         (strix_pilot.STATUSLINE_IMAGE, strix_pilot.STATUSLINE_IMAGE_SHA,
                          strix_pilot.STATUSLINE_MANIFEST))

    def test_all_eight_ordinary_routes_require_exact_job_head_pins(self):
        for repository, workflow_id in strix_pilot.ORDINARY_IMAGE_WORKFLOWS.items():
            with self.subTest(repository=repository):
                route = Route(repository, 1456482803, workflow_id, "a" * 40)
                image, sha, manifest = strix_pilot.pinned_job_image(route, self.pins)
                self.assertEqual(sha, self.pins["sha256"])
                self.assertEqual(image.name, f"sha256-{sha}.qcow2")
                self.assertEqual(manifest.name, f"sha256-{sha}.manifest.json")
                with self.assertRaises(RoutingError):
                    strix_pilot.pinned_job_image(route)
                wrong = Route(repository, 1456482803, workflow_id + 1, "a" * 40)
                with self.assertRaises(RoutingError):
                    strix_pilot.pinned_job_image(wrong, self.pins)

    def test_dispatcher_uses_real_reviewed_support_state_for_reserve_create_order(self):
        support_tools = str(strix_pilot.SUPPORT / "tools")
        with mock.patch.dict(sys.modules):
            for name in list(sys.modules):
                if name == "runner_fleet" or name.startswith("runner_fleet."):
                    del sys.modules[name]
            with mock.patch.object(sys, "path", [support_tools, *sys.path]):
                state_module = importlib.import_module("runner_fleet.state")
                maintenance_module = importlib.import_module(
                    "runner_fleet.image_maintenance"
                )
                self.assertTrue(
                    Path(state_module.__file__).resolve().is_relative_to(
                        strix_pilot.SUPPORT.resolve()
                    )
                )
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory) / "custody"
                    root.mkdir(mode=0o700)
                    images = root / "images"
                    images.mkdir(mode=0o700)
                    lock_path = images / ".image-maintenance.lock"
                    lock_bytes = b"runspindle-image-maintenance-v1 0123456789abcdef0123456789abcdef\n"
                    lock_path.write_bytes(lock_bytes)
                    lock_path.chmod(0o660)
                    lock_info = lock_path.stat()
                    dispatcher_sha = hashlib.sha256(
                        Path(strix_pilot.__file__).read_bytes()
                    ).hexdigest()
                    policy = {
                        "protocol": "runspindle-image-maintenance",
                        "version": 1,
                        "lock_path": str(lock_path),
                        "lock_identity": {
                            "device": lock_info.st_dev,
                            "inode": lock_info.st_ino,
                            "uid": lock_info.st_uid,
                            "gid": lock_info.st_gid,
                            "mode": 0o660,
                            "sha256": hashlib.sha256(lock_bytes).hexdigest(),
                        },
                        "source_participants": maintenance_module.source_fingerprints()
                        | {"dispatcher": dispatcher_sha},
                        "external_participants": {
                            name: hashlib.sha256(name.encode()).hexdigest()
                            for name in sorted(
                                maintenance_module.EXTERNAL_PARTICIPANTS
                            )
                        },
                    }
                    policy_path = images / ".image-maintenance.json"
                    policy_path.write_text(json.dumps(policy, sort_keys=True))
                    policy_path.chmod(0o400)
                    maintenance = maintenance_module.ImageMaintenance.for_test(
                        root, owner_uid=os.geteuid(), group_gid=os.getegid()
                    )
                    image_bytes = b"small disposable sealed image fixture"
                    image_sha = hashlib.sha256(image_bytes).hexdigest()
                    stage_module = importlib.import_module("runner_fleet.stage_image")
                    generation = importlib.import_module("runner_fleet.ordinary_generation")
                    donor = images / "fixture-donor.qcow2"
                    self._sealed_fixture(donor, image_bytes)
                    donor_manifest = images / "fixture-donor.json"
                    pins = dict(stage_module.PINNED_DONOR_PINS, sha256=image_sha)
                    self._sealed_fixture(donor_manifest, json.dumps({
                        "candidate_path": str(donor), **pins,
                    }).encode())
                    fixture_rows = SimpleNamespace(all_resources=lambda: [])
                    with mock.patch.object(maintenance, "seal_file", return_value=None):
                        image, _ = stage_module.stage_image(
                            donor, donor_manifest, state=fixture_rows,
                            maintenance=maintenance, expected_pins=pins,
                            ordinary_generation=True,
                        )
                    self.assertEqual(image, generation.paths(images, image_sha)[0])
                    events = []

                    class Machine:
                        def create(self, resource, **kwargs):
                            events.append("create")

                    state_type = state_module.State
                    original_reserve = state_type.reserve

                    def reserve_spy(state, *args, **kwargs):
                        events.append("reserve")
                        return original_reserve(state, *args, **kwargs)

                    with (
                        mock.patch.object(
                            state_type, "REQUIRE_IMAGE_MAINTENANCE", True
                        ),
                        mock.patch.object(
                            maintenance_module.ImageMaintenance,
                            "production",
                            return_value=maintenance,
                        ),
                        mock.patch.object(state_type, "reserve", reserve_spy),
                    ):
                        state = state_type(Path(directory) / "state")
                        self.addCleanup(state.db.close)
                        with state.lock():
                            receipt = fleet_backend.VerifiedImageReceipt._verify_for_test(
                                image, image_sha, owner_uid=os.geteuid()
                            )
                            events.append("coordination")
                            strix_pilot.require_root_image_maintenance_coordination(
                                state, image, image_sha
                            )
                            resource = strix_pilot.reserve_direct_job(
                                state,
                                {"repository": "runspindle", "id": 900},
                                {
                                    "image_path": str(image),
                                    "image_sha256": image_sha,
                                },
                                {},
                                receipt,
                            )
                            strix_pilot.create_direct_guest(
                                Machine(), resource, image_receipt=receipt
                            )
                        persisted = state.all_resources()[0]
                        self.assertEqual(
                            persisted["details"]["image_reference_v1"]["sha256"],
                            image_sha,
                        )
                    self.assertEqual(events, ["coordination", "reserve", "create"])

    def test_root_ordinary_profile_rejects_expanded_smoke_and_batch_routes(self):
        accepted = dict(
            lane="direct", smoke=None, batch=None, expanded=False,
            prepared=False, compact=False,
        )
        strix_pilot.require_root_ordinary_profile(self.route, **accepted)
        for key, value in (
            ("smoke", object()),
            ("batch", "batch-id"),
            ("expanded", True),
            ("prepared", True),
            ("compact", True),
            ("lane", "cleanup"),
        ):
            with self.subTest(key=key):
                rejected = accepted | {key: value}
                with self.assertRaisesRegex(RoutingError, "exact ordinary direct profile"):
                    strix_pilot.require_root_ordinary_profile(self.route, **rejected)

    def test_ordinary_trio_accepts_exact_reviewed_tuple_and_rejects_pair_or_trio_drift(self):
        expected = dict(strix_pilot.ROOT_REVIEWED_ORDINARY_TRIO_SHA256)
        strix_pilot._verify_root_ordinary_trio_hashes(expected)
        pair = dict(expected)
        pair["tools/fleet.py"] = "0" * 64
        with self.assertRaisesRegex(RoutingError, "support trio differs"):
            strix_pilot._verify_root_ordinary_trio_hashes(pair)
        trio = dict(expected)
        del trio["tools/runner_fleet/manager.py"]
        with self.assertRaisesRegex(RoutingError, "support trio differs"):
            strix_pilot._verify_root_ordinary_trio_hashes(trio)

    def test_stale_root_pin_and_shared_fallback_path_are_rejected(self):
        content = b"synthetic disposable qcow2 fixture"
        pins, _, manifest, read_api = self._fixture_contract(content)
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / f"sha256-{pins['sha256']}.qcow2"
            self._sealed_fixture(image, content)
            manifest["candidate_path"] = str(image)
            with mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE", image):
                with self.assertRaisesRegex(RoutingError, "exact-head validation image"):
                    strix_pilot.preflight_root_image(
                        read_api,
                        self.route,
                        {"head_sha": "b" * 40, "name": self.job_name},
                        manifest,
                        image,
                        "0" * 64,
                    )
                with self.assertRaisesRegex(RoutingError, "full-digest image selection"):
                    strix_pilot.preflight_root_image(
                        read_api,
                        self.route,
                        {"head_sha": "b" * 40, "name": self.job_name},
                        manifest,
                        strix_pilot.VALIDATION_IMAGE,
                        pins["sha256"],
                    )

    def test_root_manifest_requires_root_owned_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "root.manifest.json"
            path.write_text("{}")
            path.chmod(0o400)
            with (
                mock.patch.object(strix_pilot, "ROOT_VALIDATION_MANIFEST", path),
                mock.patch.object(
                    fleet_backend.VerifiedImageReceipt,
                    "_check_path_security",
                    lambda path: None,
                ),
            ):
                with self.assertRaisesRegex(RoutingError, "manifest is outside the exact ordinary generation"):
                    strix_pilot.read_root_trusted_manifest(path)

    def test_actual_dispatcher_rejects_nonroot_owned_image_in_production(self):
        content = b"synthetic disposable qcow2 fixture"
        events, outcome, _ = self._run_root_dispatch(content, verifier="production")
        self.assertIsInstance(outcome, RoutingError)
        self.assertIn("shared sealed image preflight failed", str(outcome))
        self.assertEqual(
            events,
            ["ordinary-trio", "deployed-guard", "host-lifetime", "policy", "policy", "image-verify"],
        )

    def test_production_path_chain_rejects_untrusted_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "fixture.qcow2"
            image.write_bytes(b"synthetic bytes")
            image.chmod(0o400)
            digest = hashlib.sha256(image.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, "parent chain"):
                fleet_backend.VerifiedImageReceipt.verify(image, digest)

    def test_production_path_acl_rejects_untrusted_writer(self):
        entries = (
            (0x01, 0x7, 0xFFFFFFFF),
            (0x02, 0x6, 12345),
            (0x04, 0x5, 0xFFFFFFFF),
            (0x10, 0x7, 0xFFFFFFFF),
            (0x20, 0x5, 0xFFFFFFFF),
        )
        raw = struct.pack("<I", 2) + b"".join(
            struct.pack("<HHI", *entry) for entry in entries
        )
        with mock.patch.object(os, "getxattr", return_value=raw):
            with self.assertRaisesRegex(ValueError, "untrusted user write"):
                fleet_backend.VerifiedImageReceipt._check_acl(
                    Path("/synthetic"), "system.posix_acl_access", 0, 0
                )

    def test_missing_closure_evidence_blocks_before_reserve_or_create(self):
        content = b"synthetic disposable qcow2 fixture"
        pins, _, manifest, read_api = self._fixture_contract(content)
        manifest.pop("quality_closure_sha256")
        state, machine = mock.Mock(), mock.Mock()
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / f"sha256-{pins['sha256']}.qcow2"
            self._sealed_fixture(image, content)
            manifest["candidate_path"] = str(image)
            with (
                mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE_PINS", pins),
                mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE", image),
            ):
                with self.assertRaisesRegex(RoutingError, "exact-head validation image"):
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
                image = Path(directory) / f"sha256-{pins['sha256']}.qcow2"
                self._sealed_fixture(image, content)
                manifest["candidate_path"] = str(image)
                with (
                    mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE_PINS", pins),
                    mock.patch.object(
                        strix_pilot, "shared_validation_image",
                        return_value=(image, pins["sha256"], image.with_name(
                            f"sha256-{pins['sha256']}.manifest.json"
                        )),
                    ),
                    mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE", image),
                    mock.patch.object(
                        fleet_backend.VerifiedImageReceipt,
                        "verify",
                        side_effect=lambda path, sha: fleet_backend.VerifiedImageReceipt._verify_for_test(
                            path, sha, owner_uid=os.geteuid()
                        ),
                    ),
                ):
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
            image = Path(directory) / f"sha256-{pins['sha256']}.qcow2"
            replacement = Path(directory) / "replacement.qcow2"
            self._sealed_fixture(image, content)
            manifest["candidate_path"] = str(image)
            with (
                mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE_PINS", pins),
                mock.patch.object(
                    strix_pilot, "shared_validation_image",
                    return_value=(image, pins["sha256"], image.with_name(
                        f"sha256-{pins['sha256']}.manifest.json"
                    )),
                ),
                mock.patch.object(strix_pilot, "ROOT_VALIDATION_IMAGE", image),
                mock.patch.object(
                    fleet_backend.VerifiedImageReceipt,
                    "verify",
                    side_effect=lambda path, sha: fleet_backend.VerifiedImageReceipt._verify_for_test(
                        path, sha, owner_uid=os.geteuid()
                    ),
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
                self._sealed_fixture(replacement, content)
                replacement.replace(image)
                with self.assertRaisesRegex(ValueError, "identity changed"):
                    strix_pilot.reserve_direct_job(state, {}, {}, {}, receipt)
                state.reserve.assert_not_called()

                # A replacement after reservation still fails before backend create.
                image.unlink()
                self._sealed_fixture(image, content)
                receipt = fleet_backend.VerifiedImageReceipt._verify_for_test(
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

    def test_backend_rejects_test_only_receipt_before_any_boot_side_effect(self):
        content = b"synthetic disposable qcow2 fixture"
        pins, _, _, _ = self._fixture_contract(content)
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "fixture.qcow2"
            replacement = Path(directory) / "replacement.qcow2"
            self._sealed_fixture(image, content)
            receipt = fleet_backend.VerifiedImageReceipt._verify_for_test(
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
            with self.assertRaisesRegex(RuntimeError, "requires a UID-0 image receipt"):
                machine.create(
                    resource,
                    network_mode="verify",
                    image_receipt=receipt,
                )
            state.update.assert_not_called()

    def test_backend_discards_owned_overlay_and_seed_if_image_changes_before_start(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            disk = root / "disk.qcow2"
            seed = root / "seed.iso"
            disk.write_bytes(b"synthetic overlay")
            seed.write_bytes(b"synthetic seed")
            disk_identity = fleet_backend.VerifiedImageReceipt._stamp(disk.lstat())
            seed_identity = fleet_backend.VerifiedImageReceipt._stamp(seed.lstat())
            fleet_backend._discard_unstarted_artifact(seed, seed_identity)
            fleet_backend._discard_unstarted_artifact(disk, disk_identity)
            self.assertFalse(seed.exists())
            self.assertFalse(disk.exists())

            replacement = root / "replacement.qcow2"
            replacement.write_bytes(b"replacement")
            expected = fleet_backend.VerifiedImageReceipt._stamp(replacement.lstat())
            replacement.unlink()
            replacement.write_bytes(b"new inode")
            with self.assertRaisesRegex(RuntimeError, "artifact identity changed"):
                fleet_backend._discard_unstarted_artifact(replacement, expected)
            self.assertTrue(replacement.exists())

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
