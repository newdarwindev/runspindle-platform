"""Disposable entrypoint tests for shared-locked overlay archival."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from tools.runner_fleet.archive_overlays import (
    ADAPTER,
    ArchiveAdapter,
    verify_installed_entrypoints,
    verify_unit_execstart,
    verify_unit_text,
)
from tools.runner_fleet.image_maintenance import ImageMaintenance, ImageMaintenanceError
from tools.runner_fleet.state import State
from tests.test_image_maintenance import _policy_file, _stamp


EXECSTART = (
    "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I -B "
    + str(ADAPTER)
    + " --apply ; ignore_errors=no ; }"
)
UNIT_TEXT = """[Unit]
RequiresMountsFor=/srv/builds /srv/runspindle-capacity-20261115 /var/lib/runspindle-fleet /home/standard/.local/state/runspindle-fleet
[Service]
ExecStart=/usr/bin/python3 -I -B /usr/local/libexec/runspindle-strix-archive-overlays.py --apply
TimeoutStartSec=8min
MemoryMax=512M
"""


class ArchiveOverlayTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name) / "custody"
        self.root.mkdir(mode=0o700)
        self.maintenance = _policy_file(self.root, Path(__file__).resolve())
        self.receipts = self.root / "receipts"
        self.receipts.mkdir(mode=0o700)

    def tearDown(self):
        self.temporary.cleanup()

    def _fixture_retained_resource(self):
        images = self.root / "images"
        images.mkdir(mode=0o700, exist_ok=True)
        base = images / "base.qcow2"
        base.write_bytes(b"approved synthetic backing image")
        base.chmod(0o444)
        base_sha = hashlib.sha256(base.read_bytes()).hexdigest()
        state_dir = self.root / "state"
        state = State(state_dir)
        state.image_maintenance = self.maintenance
        resource = state.reserve(
            {"repository": "runspindle-core", "id": 91},
            details={"image_path": str(base), "image_sha256": base_sha},
        )
        original = self.root / "retained" / resource["id"] / "slot-originals" / "disk.qcow2"
        original.parent.mkdir(mode=0o700, parents=True)
        original.write_bytes(b"deterministic retained overlay fixture")
        overlay_sha = hashlib.sha256(original.read_bytes()).hexdigest()
        dependency = {
            "overlay_path": str(original),
            "overlay_sha256": overlay_sha,
            "overlay_identity": _stamp(original.lstat()),
            "backing_path": str(base),
            "backing_sha256": base_sha,
            "backing_identity": _stamp(base.lstat()),
        }
        state.update(
            resource,
            "destroyed",
            cleanup_verified=True,
            original_retention_complete=True,
            pilot_result={"cleanup": "verified"},
            retention_custody_verified=True,
            image_retained_dependencies_v1=[dependency],
        )
        return state, resource, base, base_sha, original, overlay_sha, dependency

    def _write_receipt(self, resource, base, base_sha, original, overlay_sha):
        archive = self.receipts / f"{resource['id']}.qcow2.zst"
        subprocess.run(
            ["zstd", "-q", "-3", "-f", str(original), "-o", str(archive)],
            check=True,
            capture_output=True,
        )
        receipt = self.receipts / f"{resource['id']}.json"
        receipt.write_text(json.dumps({
            "original": str(original),
            "archive": str(archive),
            "restored_sha256": overlay_sha,
            "backing": {"base_path": str(base), "base_sha256": base_sha},
            "uid": original.stat().st_uid,
            "gid": original.stat().st_gid,
            "mode": original.stat().st_mode & 0o777,
            "restore": "Decompress to a new file and verify restored_sha256.",
        }))
        return archive, receipt

    def _seal_mock(self, path, owner, mode):
        os.chmod(path, mode)
        return _stamp(path.lstat())

    def test_archive_receipt_becomes_durable_dependency_before_source_cleanup(self):
        state, resource, base, base_sha, original, overlay_sha, dependency = self._fixture_retained_resource()
        archive, receipt = self._write_receipt(resource, base, base_sha, original, overlay_sha)
        adapter = ArchiveAdapter(
            state, self.maintenance, root=self.root, receipt_root=self.receipts,
            allowed_backings=((base, base_sha),),
        )
        with (
            patch.object(ImageMaintenance, "immutable_file", side_effect=[False, True, False, True]),
            patch.object(self.maintenance, "seal_file", side_effect=self._seal_mock),
        ):
            adapter.reconcile_receipts()
        self.assertFalse(original.exists())
        updated = state.all_resources()[0]
        archived = updated["details"]["image_retained_dependencies_v1"][0]
        self.assertEqual(archived["overlay_sha256"], overlay_sha)
        self.assertEqual(archived["archive_path"], str(archive))
        self.assertEqual(archived["receipt_path"], str(receipt))
        self.assertEqual(updated["details"]["image_reference_v1"]["state"], "retained")
        self.maintenance.verify_references(state.all_resources(), base, base_sha, forbid_target=False)
        state.db.close()

    def test_real_legacy_entrypoint_unlink_is_deferred_for_reference_reconciliation(self):
        state, _resource, _base, _base_sha, original, _overlay_sha, _dependency = self._fixture_retained_resource()
        legacy = self.root / "legacy-fixture.py"
        legacy.write_text(
            "from pathlib import Path\n"
            "def archive_overlay(*args): return 0\n"
            f"def main(): Path({str(original)!r}).unlink()\n"
        )
        adapter = ArchiveAdapter(
            state, self.maintenance, root=self.root, receipt_root=self.receipts,
            legacy=legacy, legacy_sha256=hashlib.sha256(legacy.read_bytes()).hexdigest(),
            allowed_backings=(),
        )
        adapter._execute_legacy()
        self.assertTrue(original.exists(), "legacy unlink must wait for durable receipt reconciliation")
        self.assertEqual(adapter._deferred_legacy_unlinks, (original,))
        state.db.close()

    def test_unit_ledger_is_independent_of_root_home(self):
        command = (
            "from tools.runner_fleet.archive_overlays import verify_unit_text; "
            f"verify_unit_text({UNIT_TEXT!r})"
        )
        subprocess.run(
            [sys.executable, "-B", "-c", command],
            env={**os.environ, "HOME": "/root"},
            check=True,
        )

    def test_real_legacy_namespace_enforces_stage_binding_and_no_overwrite(self):
        state, resource, _base, _base_sha, original, _overlay_sha, _dependency = self._fixture_retained_resource()
        legacy = self.root / "legacy-writer.py"
        staged = self.root / "images" / "exact-sha256.qcow2"
        candidate = {"base_path": str(staged), "base_sha256": "1" * 64}
        requested = original.with_suffix(".qcow2.zst")
        canonical = self.receipts / f"{resource['id']}.qcow2.zst"
        legacy.write_text(
            "from pathlib import Path\n"
            "def backing_images(binding): return ()\n"
            "def archive_overlay(path, info, binding, budget, archive):\n"
            "    archive.write_bytes(b'archive')\n"
            "    path.unlink()\n"
            "def main():\n"
            f"    if LEDGER != Path({str(state.directory / 'fleet.sqlite')!r}): raise RuntimeError('LEDGER was not bound')\n"
            f"    if RECEIPTS != Path({str(self.receipts)!r}): raise RuntimeError('RECEIPTS was not bound')\n"
            f"    if FLEET != Path({str(self.root)!r}): raise RuntimeError('FLEET was not bound')\n"
            f"    binding = {candidate!r}\n"
            "    if backing_images(binding) != (binding,): raise RuntimeError('staged backing not accepted')\n"
            "    if backing_images({**binding, 'base_ancestor': {}}): raise RuntimeError('staged backing with ancestor was accepted')\n"
            f"    archive_overlay(Path({str(original)!r}), None, binding, 1024, Path({str(requested)!r}))\n"
        )
        adapter = ArchiveAdapter(
            state, self.maintenance, root=self.root, receipt_root=self.receipts,
            legacy=legacy, allowed_backings=((staged, "1" * 64),),
        )
        try:
            with (
                patch("tools.runner_fleet.archive_overlays.STAGED_ROOT", staged),
                patch("tools.runner_fleet.archive_overlays.DONOR_SHA256", "1" * 64),
            ):
                adapter._execute_legacy()
                self.assertEqual(canonical.read_bytes(), b"archive")
                self.assertFalse(requested.exists())
                self.assertTrue(original.exists())
                with self.assertRaises(FileExistsError):
                    adapter._execute_legacy()
                self.assertEqual(canonical.read_bytes(), b"archive")
                self.assertTrue(original.exists())
        finally:
            state.db.close()

    def test_wrong_archive_bytes_or_wrong_source_inode_leave_original_and_state(self):
        state, resource, base, base_sha, original, overlay_sha, _ = self._fixture_retained_resource()
        archive, _ = self._write_receipt(resource, base, base_sha, original, overlay_sha)
        archive.write_bytes(b"corrupt archive")
        adapter = ArchiveAdapter(
            state, self.maintenance, root=self.root, receipt_root=self.receipts,
            allowed_backings=((base, base_sha),),
        )
        with self.assertRaisesRegex(ImageMaintenanceError, "decompression failed"):
            adapter.reconcile_receipts()
        self.assertTrue(original.exists())
        self.assertEqual(state.all_resources()[0]["details"]["image_reference_v1"]["state"], "retained")

        archive.unlink()
        self._write_receipt(resource, base, base_sha, original, overlay_sha)
        replacement = original.with_name("replacement.qcow2")
        replacement.write_bytes(original.read_bytes())
        replacement.replace(original)
        with self.assertRaisesRegex(ImageMaintenanceError, "source changed"):
            adapter.reconcile_receipts()
        self.assertTrue(original.exists())
        self.assertEqual(state.all_resources()[0]["details"]["image_retained_dependencies_v1"][0]["overlay_path"], str(original))
        state.db.close()

    def test_entrypoint_rejects_wrong_unit_and_stale_reference_before_legacy_call(self):
        with self.assertRaisesRegex(ImageMaintenanceError, "reviewed locking adapter"):
            verify_unit_execstart("{ argv[]=/usr/bin/python3 /legacy.py --apply ; }")
        with self.assertRaisesRegex(ImageMaintenanceError, "ExecStart"):
            verify_unit_text(UNIT_TEXT.replace("--apply", "--plan"))
        state, resource, base, base_sha, original, _, _ = self._fixture_retained_resource()
        base.unlink()
        legacy = self.root / "legacy.py"
        legacy.write_text("fixture legacy writer")
        legacy.chmod(0o440)
        invoked = []
        adapter = ArchiveAdapter(
            state, self.maintenance, root=self.root, receipt_root=self.receipts,
            legacy=legacy,
            legacy_sha256=hashlib.sha256(legacy.read_bytes()).hexdigest(),
            allowed_backings=((base, base_sha),),
            legacy_executor=lambda _adapter: invoked.append(True),
        )
        with self.assertRaisesRegex(ImageMaintenanceError, "disappeared"):
            adapter.run(apply=True, unit_execstart=EXECSTART, unit_text=UNIT_TEXT)
        self.assertEqual(invoked, [])
        self.assertTrue(original.exists())
        state.db.close()

    def test_installed_adapter_legacy_bytes_and_unit_must_match_exact_source(self):
        source = self.root / "reviewed-source.py"
        adapter = self.root / "installed-adapter.py"
        legacy = self.root / "legacy.py"
        source.write_text("reviewed adapter fixture")
        adapter.write_bytes(source.read_bytes())
        legacy.write_text("observed legacy archive fixture")
        source.chmod(0o644)
        adapter.chmod(0o755)
        legacy.chmod(0o440)
        adapter_path = Path("/usr/local/libexec/runspindle-strix-archive-overlays.py")
        expected_command = (
            "{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -I -B "
            + str(adapter_path) + " --apply ; ignore_errors=no ; }"
        )
        with patch(
            "tools.runner_fleet.archive_overlays.LEGACY_SHA256",
            hashlib.sha256(legacy.read_bytes()).hexdigest(),
        ):
            verify_installed_entrypoints(
                adapter_path=adapter,
                reviewed_source=source,
                legacy_path=legacy,
                unit_execstart=expected_command.replace(str(adapter_path), str(adapter)),
                unit_text=UNIT_TEXT.replace(str(ADAPTER), str(adapter)),
                owner_uid=os.getuid(),
            )
        legacy.chmod(0o644)
        legacy.write_text("changed legacy bytes")
        legacy.chmod(0o440)
        with patch(
            "tools.runner_fleet.archive_overlays.LEGACY_SHA256",
            hashlib.sha256(b"observed legacy archive fixture").hexdigest(),
        ):
            with self.assertRaisesRegex(ImageMaintenanceError, "executable identity"):
                verify_installed_entrypoints(
                    adapter_path=adapter,
                    reviewed_source=source,
                    legacy_path=legacy,
                    unit_execstart=expected_command.replace(str(adapter_path), str(adapter)),
                    unit_text=UNIT_TEXT.replace(str(ADAPTER), str(adapter)),
                    owner_uid=os.getuid(),
                )

    def test_archive_entrypoint_holds_exclusive_lock_until_receipt_recovery_finishes(self):
        images = self.root / "images"
        images.mkdir(mode=0o700, exist_ok=True)
        base = images / "base.qcow2"
        base.write_bytes(b"synthetic image for reservation contention")
        base.chmod(0o444)
        base_sha = hashlib.sha256(base.read_bytes()).hexdigest()
        state_dir = self.root / "state-concurrent"
        legacy = self.root / "legacy.py"
        legacy.write_text("fixture legacy writer")
        legacy.chmod(0o440)
        started = threading.Event()
        release = threading.Event()
        reserved = threading.Event()
        failures = []

        def run_archive():
            state = State(state_dir)
            state.image_maintenance = self.maintenance

            def hold(_adapter):
                started.set()
                if not release.wait(5):
                    raise TimeoutError("fixture barrier")

            adapter = ArchiveAdapter(
                state, self.maintenance, root=self.root, receipt_root=self.receipts,
                legacy=legacy,
                legacy_sha256=hashlib.sha256(legacy.read_bytes()).hexdigest(),
                allowed_backings=((base, base_sha),), legacy_executor=hold,
            )
            try:
                adapter.run(apply=True, unit_execstart=EXECSTART, unit_text=UNIT_TEXT)
            except BaseException as error:
                failures.append(error)
            finally:
                state.db.close()

        def reserve():
            state = State(state_dir)
            state.image_maintenance = self.maintenance
            try:
                state.reserve(
                    {"repository": "runspindle-core", "id": 92},
                    details={"image_path": str(base), "image_sha256": base_sha},
                )
                reserved.set()
            except BaseException as error:
                failures.append(error)
            finally:
                state.db.close()

        archive_thread = threading.Thread(target=run_archive)
        archive_thread.start()
        self.assertTrue(started.wait(3))
        reserve_thread = threading.Thread(target=reserve)
        reserve_thread.start()
        time.sleep(0.1)
        self.assertFalse(reserved.is_set())
        release.set()
        archive_thread.join(5)
        reserve_thread.join(5)
        self.assertFalse(archive_thread.is_alive())
        self.assertFalse(reserve_thread.is_alive())
        self.assertEqual(failures, [])
        self.assertTrue(reserved.is_set())


if __name__ == "__main__":
    unittest.main()
