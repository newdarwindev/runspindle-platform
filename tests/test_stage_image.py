"""Disposable tests for the digest-addressed protected staging entrypoint."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tools.runner_fleet.image_maintenance import ImageMaintenance, ImageMaintenanceError
from tools.runner_fleet.stage_image import (
    DONOR, DONOR_MANIFEST, DONOR_MODE, PINNED_DONOR_PINS, VAULT, pool_headroom_bytes,
    _copy_verified, stage_image, verify_production_inputs,
)
from tools.runner_fleet.state import State
from tools.runner_fleet import ordinary_generation as generation
from tests.test_image_maintenance import _policy_file


class StateFixture:
    def __init__(self, rows=None):
        self.rows = rows or []

    def all_resources(self):
        return self.rows


class StageImageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "custody"
        self.root.mkdir(mode=0o700)
        self.maintenance = _policy_file(self.root, Path(__file__).resolve())
        self.images = self.root / "images"
        self.content = b"small deterministic qcow2 byte fixture"
        self.sha = hashlib.sha256(self.content).hexdigest()
        self.pins = dict(PINNED_DONOR_PINS) | {"sha256": self.sha}
        self.source = self.images / "candidate-source.qcow2"
        self.source.write_bytes(self.content)
        self.source.chmod(0o444)
        self.manifest = self.images / "donor.json"
        self.manifest.write_text(json.dumps({"candidate_path": str(self.source), **self.pins}))
        self.manifest.chmod(0o444)

    def tearDown(self):
        self.temporary.cleanup()

    def _seal_fixture(self, path, owner, mode):
        info = path.lstat()
        self.assertEqual(info.st_uid, owner)
        self.assertEqual(info.st_mode & 0o777, mode)
        return [info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
                info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

    def test_entrypoint_stages_exact_bytes_and_all_pins_under_shared_lock(self):
        with patch.object(self.maintenance, "seal_file", side_effect=lambda path, owner, mode: self._seal_fixture(path, owner, mode)):
            image, manifest = stage_image(
                self.source, self.manifest, state=StateFixture(),
                maintenance=self.maintenance, expected_pins=self.pins,
            )
        self.assertEqual(image.name, f"sha256-{self.sha}.qcow2")
        self.assertEqual(image.read_bytes(), self.content)
        self.assertEqual(json.loads(manifest.read_text()), {"candidate_path": str(image), **self.pins})
        self.assertEqual(self.source.read_bytes(), self.content)
        self.assertEqual(self.source.stat().st_ino, self.source.lstat().st_ino)

    def test_production_only_accepts_the_pinned_root_owned_vault_pair(self):
        with (
            patch("tools.runner_fleet.stage_image._trusted_parent") as parent,
            patch.object(ImageMaintenance, "immutable_file", return_value=True) as seal,
        ):
            verify_production_inputs(DONOR, DONOR_MANIFEST, 0)
            parent.assert_called_once_with(VAULT, VAULT, 0)
            seal.assert_called_once_with(DONOR, 0, mode=DONOR_MODE)
            with self.assertRaisesRegex(ImageMaintenanceError, "exact protected vault pair"):
                verify_production_inputs(self.source, DONOR_MANIFEST, 0)
            seal.return_value = False
            with self.assertRaisesRegex(ImageMaintenanceError, "lacks immutable"):
                verify_production_inputs(DONOR, DONOR_MANIFEST, 0)

    def test_fleet_copy_does_not_grant_other_users_read_access(self):
        target = self.images / ".verified-copy"
        target.touch(mode=0o600)
        _copy_verified(
            self.source, target, self.sha, os.geteuid(), group_gid=os.getegid(),
        )
        self.assertEqual(target.read_bytes(), self.content)
        self.assertEqual(target.stat().st_gid, os.getegid())
        self.assertEqual(target.stat().st_mode & 0o777, 0o440)

    def test_live_thin_pool_counters_require_both_data_and_metadata(self):
        def observed(data, metadata):
            return json.dumps({"report": [{"lv": [{
                "lv_size": "104857600", "data_percent": data, "metadata_percent": metadata,
            }]}]})
        with patch("tools.runner_fleet.stage_image.subprocess.check_output") as observe:
            observe.return_value = observed("75", "10")
            self.assertEqual(pool_headroom_bytes(), 26214400)
            for meta in ("", "80", "NaN"):
                observe.return_value = observed("75", meta)
                with self.assertRaises(ImageMaintenanceError):
                    pool_headroom_bytes()

    def test_wrong_manifest_or_corrupt_donor_never_publishes(self):
        bad = dict(self.pins)
        bad["quality_closure_sha256"] = "0" * 64
        self.manifest.chmod(0o644)
        self.manifest.write_text(json.dumps({"candidate_path": str(self.source), **bad}))
        self.manifest.chmod(0o444)
        with self.assertRaisesRegex(ImageMaintenanceError, "does not match"):
            stage_image(self.source, self.manifest, state=StateFixture(),
                        maintenance=self.maintenance, expected_pins=self.pins)
        self.source.chmod(0o644)
        self.source.write_bytes(b"corrupt")
        self.source.chmod(0o444)
        self.manifest.chmod(0o644)
        self.manifest.write_text(json.dumps({"candidate_path": str(self.source), **self.pins}))
        self.manifest.chmod(0o444)
        with self.assertRaisesRegex(ImageMaintenanceError, "donor or staged bytes"):
            stage_image(self.source, self.manifest, state=StateFixture(),
                        maintenance=self.maintenance, expected_pins=self.pins)
        self.assertFalse((self.images / f"sha256-{self.sha}.qcow2").exists())

    def test_stale_reference_blocks_stage_before_publication(self):
        rows = [{
            "id": "stale", "phase": "running",
            "details": {"image_reference_v1": {
                "version": 1, "path": str(self.images / "missing.qcow2"),
                "sha256": "1" * 64, "identity": [1] * 9, "state": "active",
            }},
        }]
        with self.assertRaisesRegex(ImageMaintenanceError, "disappeared"):
            stage_image(self.source, self.manifest, state=StateFixture(rows),
                        maintenance=self.maintenance, expected_pins=self.pins)
        self.assertFalse((self.images / f"sha256-{self.sha}.qcow2").exists())
        self.assertEqual(self.source.read_bytes(), self.content)

    def test_interrupted_manifest_publish_keeps_evidence_and_never_overwrites(self):
        with (
            patch.object(self.maintenance, "seal_file", side_effect=lambda path, owner, mode: self._seal_fixture(path, owner, mode)),
            patch.object(self.maintenance, "publish_receipt_new", side_effect=OSError("fixture interruption")),
        ):
            with self.assertRaisesRegex(OSError, "interruption"):
                stage_image(self.source, self.manifest, state=StateFixture(),
                            maintenance=self.maintenance, expected_pins=self.pins)
        image = self.images / f"sha256-{self.sha}.qcow2"
        self.assertEqual(image.read_bytes(), self.content)
        self.assertFalse(image.with_suffix(".manifest.json").exists())
        self.assertEqual(self.source.read_bytes(), self.content)
        with patch.object(self.maintenance, "seal_file", side_effect=lambda path, owner, mode: self._seal_fixture(path, owner, mode)):
            with self.assertRaisesRegex(ImageMaintenanceError, "already exists"):
                stage_image(self.source, self.manifest, state=StateFixture(),
                            maintenance=self.maintenance, expected_pins=self.pins)

    def _stage_generation(self, state):
        with patch.object(self.maintenance, "seal_file", side_effect=self._seal_fixture):
            return stage_image(
                self.source, self.manifest, state=state, maintenance=self.maintenance,
                expected_pins=self.pins, ordinary_generation=True,
            )

    def _admit_generation(self, rows, image):
        with self.maintenance.locked(exclusive=False, participant="stage_image"):
            generation.verify_admission(self.maintenance, rows, image, self.sha)

    def test_generation_checks_guest_process_outside_the_ledger(self):
        from tools.runner_fleet.stage_image import require_no_guest_processes

        proc = self.root / "mock-proc"
        (proc / "100").mkdir(parents=True)
        (proc / "100" / "comm").write_text("shell")
        require_no_guest_processes(proc)
        (proc / "100" / "comm").write_text("qemu-system-x86")
        with self.assertRaisesRegex(ImageMaintenanceError, "must be drained"):
            require_no_guest_processes(proc)

    def test_generation_admits_without_reading_disjoint_old_archives(self):
        rows = [{
            "id": f"legacy-{index}", "created": index + 1, "phase": "destroyed",
            "details": {"old_archive": str(self.root / "absent-legacy-archive.qcow2")},
        } for index in range(5000)]
        old = json.dumps(rows, sort_keys=True)
        image, manifest = self._stage_generation(StateFixture(rows))
        self.assertEqual(image, generation.paths(self.images, self.sha)[0])
        self.assertEqual(image.read_bytes(), self.content)
        self.assertEqual(json.loads(manifest.read_text()), {
            "candidate_path": str(image), **self.pins,
        })
        self._admit_generation(rows, image)
        self.assertEqual(json.dumps(rows, sort_keys=True), old)
        with self.assertRaisesRegex(ImageMaintenanceError, "historical image reference"):
            self.maintenance.verify_references(rows, image, self.sha, forbid_target=False)
        with self.assertRaisesRegex(ImageMaintenanceError, "already exists"):
            self._stage_generation(StateFixture(rows))

    def test_current_unknowns_cannot_be_classified_as_legacy(self):
        legacy = {"id": "old", "created": 1, "phase": "destroyed", "details": {}}
        image, _ = self._stage_generation(StateFixture([legacy]))
        for phase, expected in (("running", "active guest"), ("destroyed", "historical image")):
            with self.subTest(phase=phase), self.assertRaisesRegex(ImageMaintenanceError, expected):
                self._admit_generation([legacy, {
                    "id": "new", "created": 2, "phase": phase, "details": {},
                }], image)
        with self.assertRaisesRegex(ImageMaintenanceError, "historical boundary changed"):
            self._admit_generation([], image)
        with self.assertRaisesRegex(ImageMaintenanceError, "stopped and namespace-disjoint"):
            self._admit_generation([dict(legacy, phase="running")], image)
        with self.assertRaisesRegex(ImageMaintenanceError, "historical boundary changed"):
            self._admit_generation([dict(legacy, id="different")], image)

    def test_generation_refuses_a_preexisting_namespace_claim_or_active_ledger(self):
        path, _, _ = generation.paths(self.images, self.sha)
        for row in ({"id": "old", "created": 1, "phase": "destroyed",
                     "details": {"backing": str(path)}},
                    {"id": "busy", "created": 1, "phase": "running", "details": {}}):
            with self.subTest(row=row), self.assertRaisesRegex(ImageMaintenanceError, "namespace-disjoint"):
                self._stage_generation(StateFixture([row]))
            self.assertFalse(path.parent.exists())

    def test_generation_rejects_unsealed_receipt_and_changed_manifest(self):
        image, manifest = self._stage_generation(StateFixture())
        _, _, receipt = generation.paths(self.images, self.sha)
        self._admit_generation([], image)
        receipt.chmod(0o644)
        with self.assertRaisesRegex(ImageMaintenanceError, "not sealed"):
            self._admit_generation([], image)
        receipt.chmod(0o444)
        manifest.chmod(0o644)
        manifest.write_text("{}")
        manifest.chmod(0o444)
        with self.assertRaisesRegex(ImageMaintenanceError, "no longer matches"):
            self._admit_generation([], image)

    def test_generation_incomplete_receipt_is_not_retryable_or_admissible(self):
        image, manifest, receipt = generation.paths(self.images, self.sha)
        publish = self.maintenance.publish_receipt_new

        def interrupt(temp, path, digest, **kw):
            if path == receipt:
                raise OSError("qualification interruption")
            return publish(temp, path, digest, **kw)

        with patch.object(self.maintenance, "publish_receipt_new", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "qualification interruption"):
                self._stage_generation(StateFixture())
        self.assertTrue(image.exists())
        self.assertTrue(manifest.exists())
        self.assertFalse(receipt.exists())
        with self.assertRaisesRegex(ImageMaintenanceError, "qualification is unavailable"):
            self._admit_generation([], image)
        with self.assertRaisesRegex(ImageMaintenanceError, "already exists"):
            self._stage_generation(StateFixture())

    def test_real_state_reservation_binds_only_published_generation(self):
        from tools.runner_fleet.stage_image import ReadOnlyStagingLedger

        state = State(self.root / "local-state")
        state.image_maintenance = self.maintenance
        image, _ = self._stage_generation(ReadOnlyStagingLedger(state.directory))
        row = state.reserve({"repository": "runspindle", "id": 42}, details={
            "image_path": str(image), "image_sha256": self.sha,
        })
        self.assertEqual(row["details"]["image_reference_v1"]["path"], str(image))
        self.assertEqual(row["details"]["image_reference_v1"]["sha256"], self.sha)
        self._admit_generation(state.all_resources(), image)
        state.db.close()

    def test_stage_entrypoint_holds_exclusive_lock_against_durable_reservation(self):
        started = threading.Event()
        release = threading.Event()
        reserved = threading.Event()
        failures = []
        original_copy = __import__(
            "tools.runner_fleet.stage_image", fromlist=["_copy_verified"]
        )._copy_verified

        def blocked_copy(source, temporary, expected_sha, owner_uid):
            started.set()
            if not release.wait(5):
                raise TimeoutError("fixture stage barrier")
            original_copy(source, temporary, expected_sha, owner_uid)

        def stage_worker():
            try:
                with (
                    patch("tools.runner_fleet.stage_image._copy_verified", blocked_copy),
                    patch.object(self.maintenance, "seal_file", side_effect=lambda path, owner, mode: self._seal_fixture(path, owner, mode)),
                ):
                    stage_image(
                        self.source, self.manifest, state=StateFixture(),
                        maintenance=self.maintenance, expected_pins=self.pins,
                    )
            except BaseException as error:
                failures.append(error)

        def reservation_worker():
            state = State(self.root / "state-concurrent")
            state.image_maintenance = self.maintenance
            try:
                state.reserve(
                    {"repository": "runspindle-core", "id": 93},
                    details={"image_path": str(self.source), "image_sha256": self.sha},
                )
                reserved.set()
            except BaseException as error:
                failures.append(error)
            finally:
                state.db.close()

        staging = threading.Thread(target=stage_worker)
        staging.start()
        self.assertTrue(started.wait(3))
        reservation = threading.Thread(target=reservation_worker)
        reservation.start()
        time.sleep(0.1)
        self.assertFalse(reserved.is_set())
        release.set()
        staging.join(5)
        reservation.join(5)
        self.assertFalse(staging.is_alive())
        self.assertFalse(reservation.is_alive())
        self.assertEqual(failures, [])
        self.assertTrue(reserved.is_set())


if __name__ == "__main__":
    unittest.main()
