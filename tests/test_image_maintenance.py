"""Disposable concurrency and fail-closed tests for Strix image custody."""

from __future__ import annotations

import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

from tools.runner_fleet.image_maintenance import (
    ImageMaintenance,
    ImageMaintenanceError,
    EXTERNAL_PARTICIPANTS,
    LOCK_BYTES_PREFIX,
    PROTOCOL,
    VERSION,
    _stamp,
    source_fingerprints,
)
from tools.runner_fleet.state import State
from tools.runner_fleet import build_image


def _policy_file(root: Path, dispatcher: Path) -> ImageMaintenance:
    images = root / "images"
    images.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = images / ".image-maintenance.lock"
    lock.write_bytes(LOCK_BYTES_PREFIX + b"0123456789abcdef0123456789abcdef\n")
    lock.chmod(0o660)
    info = lock.stat()
    policy = {
        "protocol": PROTOCOL,
        "version": VERSION,
        "lock_path": str(lock),
        "lock_identity": {
            "device": info.st_dev,
            "inode": info.st_ino,
            "uid": info.st_uid,
            "gid": info.st_gid,
            "mode": 0o660,
            "sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
        },
        "source_participants": source_fingerprints()
        | {"dispatcher": hashlib.sha256(dispatcher.read_bytes()).hexdigest()},
        "external_participants": {
            name: hashlib.sha256(name.encode()).hexdigest()
            for name in sorted(EXTERNAL_PARTICIPANTS)
        },
    }
    policy_path = images / ".image-maintenance.json"
    policy_path.write_text(json.dumps(policy, sort_keys=True))
    policy_path.chmod(0o400)
    return ImageMaintenance.for_test(
        root, owner_uid=os.geteuid(), group_gid=os.getegid()
    )


def _reserve_worker(root, state_dir, image, sha, ready, release, outcome):
    lock = ImageMaintenance.for_test(
        Path(root), owner_uid=os.geteuid(), group_gid=os.getegid()
    )
    state = State(state_dir)
    try:
        with lock.locked(exclusive=False, participant="state"):
            ready.set()
            if not release.wait(10):
                outcome.put("reservation barrier timed out")
                return
            state.reserve(
                {"repository": "runspindle-core", "id": 81},
                details={"image_path": image, "image_sha256": sha},
            )
        outcome.put("reserved")
    except BaseException as error:
        outcome.put(type(error).__name__ + ": " + str(error))
    finally:
        state.db.close()


def _crash_after_reserve(root, state_dir, image, sha, ready):
    lock = ImageMaintenance.for_test(
        Path(root), owner_uid=os.geteuid(), group_gid=os.getegid()
    )
    state = State(state_dir)
    with lock.locked(exclusive=False, participant="state"):
        state.reserve(
            {"repository": "runspindle-core", "id": 82},
            details={"image_path": image, "image_sha256": sha},
        )
        ready.set()
        os._exit(17)


def _prune_worker(root, state_dir, image, sha, attempting, done, result):
    lock = ImageMaintenance.for_test(
        Path(root), owner_uid=os.geteuid(), group_gid=os.getegid()
    )
    state = State(state_dir)
    try:
        attempting.set()
        lock.prune_image(state, Path(image), sha)
        result.put("pruned")
    except BaseException as error:
        result.put(type(error).__name__ + ": " + str(error))
    finally:
        done.set()
        state.db.close()


def _helper_reader_worker(root, ready):
    lock = ImageMaintenance.for_test(
        Path(root), owner_uid=os.geteuid(), group_gid=os.getegid()
    )
    with lock.locked(exclusive=False, participant="host_helper"):
        ready.set()


def _publish_worker(root, temporary, destination, sha, attempting, done, result):
    lock = ImageMaintenance.for_test(
        Path(root), owner_uid=os.geteuid(), group_gid=os.getegid()
    )
    try:
        attempting.set()
        lock.publish_new(Path(temporary), Path(destination), sha, participant="build_image")
        result.put("published")
    except BaseException as error:
        result.put(type(error).__name__ + ": " + str(error))
    finally:
        done.set()


class ImageMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "trusted"
        self.root.mkdir(mode=0o700)
        self.dispatcher = Path(__file__).resolve()
        self.lock = _policy_file(self.root, self.dispatcher)

    def tearDown(self):
        self.temporary.cleanup()

    def fixture_image(self, name="candidate-abcdef012345.qcow2", content=b"small sealed fixture"):
        path = self.root / "images" / name
        path.write_bytes(content)
        path.chmod(0o440)
        return path, hashlib.sha256(content).hexdigest()

    def test_preparation_transitions_block_writer_and_do_not_deadlock_helper(self):
        context = multiprocessing.get_context("spawn")
        state_dir = self.root / "state"
        state = State(state_dir)
        self.addCleanup(state.db.close)
        state.image_maintenance = self.lock
        base, base_sha = self.fixture_image("ubuntu-base.qcow2")
        source = "b" * 40
        temporary, candidate_sha = self.fixture_image("prep-standalone.qcow2")
        candidate = self.root / "images" / f"candidate-{source[:12]}.qcow2"
        ready = context.Event()
        helper = context.Process(target=_helper_reader_worker, args=(self.root, ready))
        with state.lock():
            resource = state.reserve(
                {"repository": "runspindle-platform", "id": -2, "head_sha": source},
                details={"image_path": str(base), "image_sha256": base_sha},
            )
            helper.start()
            try:
                self.assertTrue(
                    ready.wait(5), "root helper's shared custody must not block"
                )
            finally:
                helper.join(5)
                if helper.is_alive():
                    helper.terminate()
                    helper.join()
            self.assertEqual(helper.exitcode, 0)

        with self.assertRaisesRegex(ImageMaintenanceError, "active preparation"):
            self.lock.prune_image(state, candidate, candidate_sha)

        attempting, done = context.Event(), context.Event()
        result = context.Queue()
        writer = context.Process(
            target=_prune_worker,
            args=(
                self.root,
                state_dir,
                candidate,
                candidate_sha,
                attempting,
                done,
                result,
            ),
        )
        try:
            with build_image.preparation_phase(state, resource, source, publishing=True) as current:
                writer.start()
                self.assertTrue(
                    attempting.wait(5), "competing writer did not reach lock"
                )
                self.assertFalse(
                    done.wait(0.2), "competing writer crossed exclusive lock"
                )
                def local_move(argv):
                    self.assertEqual(argv[:3], ["sudo", "-n", "mv"])
                    return subprocess.run(argv[2:], check=True, capture_output=True, text=True)

                with (
                    patch.object(build_image, "ROOT", self.root),
                    patch.object(build_image.ImageMaintenance, "production", return_value=self.lock),
                    patch.object(build_image, "verify_private_candidate"),
                    patch.object(build_image, "execute", side_effect=local_move),
                ):
                    build_image.publish_private_candidate(temporary, candidate, os.getegid())
                state.update(current, "isolated", candidate_publication_verified=True)
            self.assertTrue(
                done.wait(5), "competing writer did not finish after phase ended"
            )
            self.assertIn("active preparation", result.get(timeout=2))
        finally:
            if writer.pid is not None:
                writer.join(5)
                if writer.is_alive():
                    writer.terminate()
                    writer.join()
            result.close()

        with self.assertRaisesRegex(RuntimeError, "source changed"):
            with build_image.preparation_phase(state, resource, "a" * 40):
                self.fail("unexpected source crossed the preparation gate")
        with build_image.preparation_phase(state, resource, source) as current:
            self.assertTrue(current["details"]["candidate_publication_verified"])
        self.assertEqual(candidate.read_bytes(), b"small sealed fixture")

    def test_lock_accepts_attested_identity_and_rejects_alias_and_symlink(self):
        with self.lock.locked(exclusive=False, participant="state"):
            self.assertTrue(True)
        alias = self.root / "alias"
        alias.symlink_to(self.root / "images", target_is_directory=True)
        unsafe = ImageMaintenance.for_test(
            self.root, owner_uid=os.geteuid(), group_gid=os.getegid()
        )
        unsafe.lock_path = alias / ".image-maintenance.lock"
        with self.assertRaises(ImageMaintenanceError):
            with unsafe.locked(exclusive=False, participant="state"):
                pass
        lock_path = self.root / "images" / ".image-maintenance.lock"
        replacement = self.root / "images" / "replacement"
        replacement.write_bytes(lock_path.read_bytes())
        replacement.chmod(0o660)
        replacement.replace(lock_path)
        with self.assertRaisesRegex(ImageMaintenanceError, "identity differs"):
            with self.lock.locked(exclusive=False, participant="state"):
                pass

    def test_missing_writer_attestation_and_protocol_version_fail_closed(self):
        path = self.root / "images" / ".image-maintenance.json"
        policy = json.loads(path.read_text())
        policy["external_participants"].pop("out-of-band-overlay-maintenance")
        path.chmod(0o600)
        path.write_text(json.dumps(policy))
        path.chmod(0o400)
        with self.assertRaisesRegex(ImageMaintenanceError, "coverage is incomplete"):
            with self.lock.locked(exclusive=False, participant="state"):
                pass
        path.chmod(0o600)
        _policy_file(self.root, self.dispatcher)
        policy = json.loads(path.read_text())
        policy["version"] = VERSION + 1
        path.chmod(0o600)
        path.write_text(json.dumps(policy))
        path.chmod(0o400)
        with self.assertRaisesRegex(ImageMaintenanceError, "version differs"):
            with self.lock.locked(exclusive=False, participant="state"):
                pass

    def test_concurrent_reserve_publish_prune_serializes_and_reference_wins(self):
        image, sha = self.fixture_image()
        temp_bytes = b"new image bytes"
        new_sha = hashlib.sha256(temp_bytes).hexdigest()
        temporary = self.root / "images" / "temporary.qcow2"
        temporary.write_bytes(temp_bytes)
        temporary.chmod(0o440)
        destination = self.root / "images" / f"sha256-{new_sha}.qcow2"
        state_dir = self.root / "state"
        State(state_dir).db.close()
        ctx = multiprocessing.get_context("spawn")
        ready, release = ctx.Event(), ctx.Event()
        reserve_result = ctx.Queue()
        reserver = ctx.Process(
            target=_reserve_worker,
            args=(str(self.root), str(state_dir), str(image), sha, ready, release, reserve_result),
        )
        reserver.start()
        self.assertTrue(ready.wait(10))
        prune_attempting, prune_done, prune_result = ctx.Event(), ctx.Event(), ctx.Queue()
        publisher_attempting, publish_done, publish_result = ctx.Event(), ctx.Event(), ctx.Queue()
        pruner = ctx.Process(
            target=_prune_worker,
            args=(str(self.root), str(state_dir), str(image), sha, prune_attempting, prune_done, prune_result),
        )
        publisher = ctx.Process(
            target=_publish_worker,
            args=(str(self.root), str(temporary), str(destination), new_sha,
                  publisher_attempting, publish_done, publish_result),
        )
        pruner.start()
        publisher.start()
        self.assertTrue(prune_attempting.wait(10))
        self.assertTrue(publisher_attempting.wait(10))
        self.assertFalse(prune_done.wait(0.1))
        self.assertFalse(publish_done.wait(0.1))
        release.set()
        for process in (reserver, pruner, publisher):
            process.join(10)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(reserve_result.get(timeout=2), "reserved")
        self.assertIn("referenced", prune_result.get(timeout=2))
        self.assertEqual(publish_result.get(timeout=2), "published")
        self.assertTrue(image.exists())
        self.assertEqual(destination.read_bytes(), temp_bytes)

    def test_crash_after_reservation_keeps_uncertain_durable_reference(self):
        image, sha = self.fixture_image()
        state_dir = self.root / "state-crash"
        State(state_dir).db.close()
        ctx = multiprocessing.get_context("spawn")
        ready = ctx.Event()
        child = ctx.Process(
            target=_crash_after_reserve,
            args=(str(self.root), str(state_dir), str(image), sha, ready),
        )
        child.start()
        self.assertTrue(ready.wait(10))
        child.join(10)
        self.assertEqual(child.exitcode, 17)
        state = State(state_dir)
        self.addCleanup(state.db.close)
        with self.assertRaisesRegex(ImageMaintenanceError, "referenced"):
            self.lock.prune_image(state, image, sha)

    def test_retained_overlay_loss_blocks_reuse_and_prune(self):
        image, sha = self.fixture_image()
        overlay = self.root / "retained-overlay.qcow2"
        overlay.write_bytes(b"retained overlay")
        overlay.chmod(0o440)
        state = State(self.root / "state-retained")
        self.addCleanup(state.db.close)
        resource = state.reserve(
            {"repository": "runspindle-core", "id": 83},
            details={"image_path": str(image), "image_sha256": sha},
        )
        dependency = {
            "overlay_path": str(overlay),
            "overlay_sha256": hashlib.sha256(overlay.read_bytes()).hexdigest(),
            "overlay_identity": list(_stamp(overlay.lstat())),
            "backing_path": str(image),
            "backing_sha256": sha,
            "backing_identity": list(_stamp(image.lstat())),
        }
        state.update(
            resource,
            "destroyed",
            cleanup_verified=True,
            retention_custody_verified=True,
            image_retained_dependencies_v1=[dependency],
        )
        other, other_sha = self.fixture_image("candidate-123456789abc.qcow2", b"other")
        self.lock.verify_references(state.all_resources(), other, other_sha, forbid_target=False)
        overlay.unlink()
        with self.assertRaisesRegex(ImageMaintenanceError, "retained disk identity"):
            self.lock.verify_references(state.all_resources(), other, other_sha, forbid_target=False)

    def test_retained_file_without_root_immutable_flag_is_not_trusted(self):
        overlay = self.root / "ordinary-retained.qcow2"
        overlay.write_bytes(b"retained bytes")
        overlay.chmod(0o400)
        self.assertFalse(ImageMaintenance.immutable_file(overlay, os.geteuid()))

    def test_uncertain_or_legacy_active_reference_blocks_mutation(self):
        image, sha = self.fixture_image()
        state = State(self.root / "state-legacy")
        self.addCleanup(state.db.close)
        state.reserve({"repository": "runspindle-core", "id": 84})
        with self.assertRaisesRegex(ImageMaintenanceError, "unknown image reference"):
            self.lock.verify_references(state.all_resources(), image, sha, forbid_target=False)

    def test_same_target_replacement_with_active_reference_blocks_reservation_audit(self):
        image, sha = self.fixture_image()
        state = State(self.root / "state-replaced")
        self.addCleanup(state.db.close)
        state.reserve(
            {"repository": "runspindle-core", "id": 85},
            details={"image_path": str(image), "image_sha256": sha},
        )
        replacement = self.root / "images" / "replacement.qcow2"
        replacement.write_bytes(image.read_bytes())
        replacement.chmod(0o440)
        replacement.replace(image)
        with self.assertRaisesRegex(ImageMaintenanceError, "identity changed"):
            self.lock.verify_references(state.all_resources(), image, sha, forbid_target=False)


if __name__ == "__main__":
    unittest.main()
