"""Run the real preparation teardown against disposable test-owned files."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from tools.runner_fleet import backend
from tools.runner_fleet import build_image as build


class PreparationRetentionFloorTests(unittest.TestCase):
    def exercise(
        self,
        headroom: int | None,
        *,
        comparison: int = 0,
        job: int = -2,
        seal: bool = True,
        real_qemu: bool = False,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            identity = "a" * 32
            resource: dict[str, Any] = {
                "id": identity,
                "slot": 0,
                "repository": "runspindle-platform",
                "requested_job": job,
                "details": {"image_overlay_expected": True},
            }
            state = Mock(directory=root / "state")
            state.active.return_value = [resource]
            machine = backend.Backend(state, preparation_source_sha="b" * 40)
            directory = machine.directory(resource)
            slot = root / "slots/0"
            slot.mkdir(parents=True)
            archive = root / "retained" / identity
            archive.mkdir(parents=True)
            disk = slot / "disk.qcow2"
            candidate = root / "candidate.qcow2"
            if real_qemu:
                subprocess.run(
                    ["qemu-img", "create", "-f", "qcow2", str(disk), "1M"],
                    check=True,
                    capture_output=True,
                )
                subprocess.run(
                    ["qemu-img", "convert", "-O", "qcow2", str(disk), str(candidate)],
                    check=True,
                    capture_output=True,
                )
            else:
                disk.write_bytes(b"synthetic overlay")
                candidate.write_bytes(b"standalone synthetic replacement")
            candidate_bytes = candidate.read_bytes()
            log = directory / "image-build.log"
            log.write_bytes(b"keep build evidence")
            (slot / "serial.log").write_bytes(b"keep complete serial")
            (slot / "seed.iso").write_bytes(b"keep seed")
            (directory / "key").write_bytes(b"keep ephemeral key receipt")
            manifest = {
                "sha256": backend.digest(candidate),
                "build_log_sha256": backend.digest(log),
            }
            receipt = root / "manifest.json"
            receipt.write_text(json.dumps(manifest))
            commands: list[list[str]] = []
            minimum = (124 + backend.GUEST_DISK_GIB + 8) * build.GIB

            def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                self.assertEqual(argv[0], "qemu-img")
                commands.append(argv)
                if real_qemu:
                    return subprocess.run(
                        argv, capture_output=True, text=True, **kwargs
                    )
                if argv[1] == "info":
                    return subprocess.CompletedProcess(
                        argv, 0, '{"format": "qcow2"}', ""
                    )
                self.assertEqual(argv[1], "compare")
                return subprocess.CompletedProcess(argv, comparison, "", "")

            def helper(command: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
                if command == "observe":
                    return {
                        "resource_id": identity,
                        "ActiveState": "inactive",
                        "MainPID": "0",
                        "ControlGroup": "",
                    }
                self.assertEqual(command, "seal-retained")
                self.assertTrue(
                    disk.exists(), "overlay must still exist when evidence is sealed"
                )
                return {"status": "sealed" if seal else "failed"}

            pool = Mock(return_value=headroom)
            if headroom is None:
                pool.side_effect = RuntimeError("backing capacity unknown")
            with (
                patch.object(build, "ROOT", root),
                patch.object(backend, "ROOT", root),
                patch.object(build, "preparation_pool_free_bytes", pool),
                patch.object(
                    build.shutil,
                    "disk_usage",
                    return_value=SimpleNamespace(free=minimum * 2),
                ),
                patch.object(build, "verify_private_candidate"),
                patch.object(build, "execute", side_effect=run),
                patch.object(backend, "helper", side_effect=helper),
                patch.object(backend, "snapshot_guest_disk") as snapshot,
            ):
                if headroom is not None and headroom >= minimum:
                    # Assert the existing mandatory-retention path was selected, without
                    # substituting a success for the separate QEMU snapshot tests.
                    resource["details"]["image_sha256"] = "c" * 64
                    snapshot.side_effect = RuntimeError("snapshot path reached")
                    with patch.object(backend, "helper"):
                        with self.assertRaisesRegex(
                            RuntimeError, "snapshot path reached"
                        ):
                            build.finish_preparation_guest(
                                state,
                                machine,
                                resource,
                                candidate,
                                0,
                                manifest,
                                receipt,
                                log,
                                30,
                            )
                    snapshot.assert_called_once()
                    self.assertEqual(commands, [])
                elif headroom is None or comparison or job != -2 or not seal:
                    with self.assertRaises(RuntimeError):
                        build.finish_preparation_guest(
                            state,
                            machine,
                            resource,
                            candidate,
                            0,
                            manifest,
                            receipt,
                            log,
                            30,
                        )
                    snapshot.assert_not_called()
                    state.update.assert_not_called()
                else:
                    build.finish_preparation_guest(
                        state,
                        machine,
                        resource,
                        candidate,
                        0,
                        manifest,
                        receipt,
                        log,
                        30,
                    )
                    snapshot.assert_not_called()
                    state.update.assert_called_once()
                    self.assertEqual(
                        next(archive.glob("serial-original-*")).read_bytes(),
                        b"keep complete serial",
                    )
                    self.assertEqual(
                        next(archive.glob("seed-original-*")).read_bytes(), b"keep seed"
                    )
                    self.assertEqual(
                        (directory / "serial.log").read_bytes(), b"keep complete serial"
                    )
                    self.assertTrue(
                        (directory / "preparation-disk-disposal-intent.json").is_file()
                    )

            removed = (
                headroom is not None
                and headroom < minimum
                and not comparison
                and job == -2
                and seal
            )
            self.assertEqual(disk.exists(), not removed)
            self.assertEqual(candidate.read_bytes(), candidate_bytes)
            self.assertEqual(log.read_bytes(), b"keep build evidence")
            self.assertEqual(json.loads(receipt.read_text()), manifest)

    def test_below_equal_and_above_physical_floor(self) -> None:
        minimum = (124 + backend.GUEST_DISK_GIB + 8) * build.GIB
        for headroom in (minimum - 1, minimum, minimum + 1):
            with self.subTest(headroom=headroom):
                self.exercise(headroom)

    @unittest.skipUnless(shutil.which("qemu-img"), "qemu-img is unavailable")
    def test_real_qemu_compare_with_two_tiny_independent_images(self) -> None:
        self.exercise(0, real_qemu=True)

    def test_unknown_backing_neither_snapshots_nor_removes(self) -> None:
        self.exercise(None)

    def test_non_preparation_guest_is_protected(self) -> None:
        self.exercise(0, job=-1)

    def test_failed_compare_leaves_overlay_and_no_cleanup_claim(self) -> None:
        self.exercise(0, comparison=1)

    def test_failed_seal_leaves_overlay_and_no_cleanup_claim(self) -> None:
        self.exercise(0, seal=False)


if __name__ == "__main__":
    unittest.main()
