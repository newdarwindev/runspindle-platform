import hashlib
import json
import tempfile
import unittest
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Unpack
from unittest.mock import patch

from tools.check_sealed_image_retention import RetentionResult, check


class SealedImageRetention(unittest.TestCase):
    def setUp(self) -> None:
        mock = patch(
            "tools.check_sealed_image_retention.inspect_local_image", return_value={}
        )
        mock.start()
        self.addCleanup(mock.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Path(temporary.name)
        self.pin = self.store / "pin.json"
        self.image = self.store / "candidate-1234567890ab.qcow2"
        value = b"sealed fixture"
        self.image.write_bytes(value)
        self.image.chmod(0o440)
        self.pin.write_text(
            json.dumps(
                {
                    "candidate_path": str(self.image),
                    "sha256": hashlib.sha256(value).hexdigest(),
                }
            )
        )

    def test_sealed_image_is_verified_read_only(self) -> None:
        self.assertEqual(check(self.store, [self.pin], [])["status"], "verified")

    def test_absent_backing_metadata_is_valid_standalone_image(self) -> None:
        self.assertEqual(
            check(self.store, [self.pin], [])["pins"][self.image.name]["status"],
            "verified",
        )

    def test_pin_and_hard_link_cannot_be_reclaimed(self) -> None:
        alias = self.store / "alias.qcow2"
        alias.hardlink_to(self.image)
        result = check(self.store, [self.pin], [self.image, alias])
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(
            result["protected_reclaim_targets"], [self.image.name, alias.name]
        )

    def test_protects_parent_directory(self) -> None:
        self.assertEqual(
            check(self.store, [self.pin], [self.store])["status"], "blocked"
        )

    def test_writable_and_corrupt_files_are_distinct(self) -> None:
        self.image.chmod(0o640)
        self.assertEqual(
            check(self.store, [self.pin], [])["pins"][self.image.name]["status"],
            "not_sealed",
        )
        self.image.write_bytes(b"bad")
        self.image.chmod(0o440)
        self.assertEqual(
            check(self.store, [self.pin], [])["pins"][self.image.name]["status"],
            "digest_mismatch",
        )

    def test_missing_or_symlink_blocks(self) -> None:
        self.image.unlink()
        self.assertEqual(
            check(self.store, [self.pin], [self.image])["status"], "blocked"
        )
        alias = self.store / "elsewhere"
        alias.write_bytes(b"sealed fixture")
        alias.chmod(0o440)
        self.image.symlink_to(alias)
        self.assertEqual(
            check(self.store, [self.pin], [])["pins"][self.image.name]["status"],
            "unsafe_backing_path",
        )

    def test_wrong_store_and_duplicate_manifest_rejected(self) -> None:
        with self.assertRaises(ValueError):
            check(self.store, [self.pin, self.pin], [])
        path = self.store / "other"
        path.mkdir()
        with self.assertRaises(ValueError):
            check(path, [self.pin], [])


class RealBackingChains(unittest.TestCase):
    def setUp(self) -> None:
        import shutil
        import subprocess

        if not shutil.which("qemu-img"):
            self.skipTest("qemu-img unavailable; real backing-chain tests not run")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Path(temporary.name)
        self.base = self.store / "base.qcow2"
        self.top = self.store / "candidate-1234567890ab.qcow2"
        subprocess.run(
            ["qemu-img", "create", "-q", "-f", "qcow2", str(self.base), "1M"],
            check=True,
        )
        subprocess.run(
            [
                "qemu-img",
                "create",
                "-q",
                "-f",
                "qcow2",
                "-F",
                "qcow2",
                "-b",
                str(self.base),
                str(self.top),
            ],
            check=True,
        )
        self.base.chmod(0o440)
        self.top.chmod(0o440)
        self.pin = self.store / "pin.json"
        self.write_pin()

    def write_pin(self, backing: bool = True) -> None:
        self.pin.write_text(
            json.dumps(
                {
                    "candidate_path": str(self.top),
                    "sha256": hashlib.sha256(self.top.read_bytes()).hexdigest(),
                    "backing_images": {
                        str(self.base): hashlib.sha256(
                            self.base.read_bytes()
                        ).hexdigest()
                    }
                    if backing
                    else {},
                }
            )
        )

    def check(self, targets: Iterable[Path] = ()) -> RetentionResult:
        return check(self.store, [self.pin], list(targets))

    def test_real_chain_verified_without_modification(self) -> None:
        before = [p.stat() for p in (self.top, self.base)]
        self.assertEqual(self.check()["status"], "verified")
        self.assertEqual(before, [p.stat() for p in (self.top, self.base)])

    def test_base_parent_and_hardlink_are_protected(self) -> None:
        alias = self.store / "base-alias"
        alias.hardlink_to(self.base)
        result = self.check([self.base, alias, self.store])
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(len(result["protected_reclaim_targets"]), 3)

    def test_unpinned_base_blocks_even_without_reclaim_request(self) -> None:
        self.write_pin(backing=False)
        self.assertEqual(
            self.check()["pins"][self.top.name]["status"], "unpinned_backing_image"
        )

    def test_bad_base_digest_and_writable_base_block(self) -> None:
        self.base.chmod(0o640)
        self.assertEqual(self.check()["pins"][self.top.name]["status"], "not_sealed")
        with self.base.open("ab") as f:
            f.write(b"changed")
        self.base.chmod(0o440)
        self.assertEqual(
            self.check()["pins"][self.top.name]["status"], "digest_mismatch"
        )

    def test_remote_backing_protocol_rejected_before_open(self) -> None:
        with patch(
            "tools.check_sealed_image_retention.inspect_local_image",
            return_value={
                "backing-filename": "https://example.invalid/base",
                "backing-filename-format": "qcow2",
            },
        ) as inspector:
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"], "unsafe_backing_path"
            )
            self.assertEqual(inspector.call_count, 1)

    def test_present_false_like_backing_metadata_is_not_no_backing(self) -> None:
        backing: object
        for backing in (0, False, [], {}, ""):
            with (
                self.subTest(backing=backing),
                patch(
                    "tools.check_sealed_image_retention.inspect_local_image",
                    return_value={
                        "format-specific": {"data": {}},
                        "backing-filename": backing,
                        "backing-filename-format": "qcow2",
                    },
                ),
            ):
                self.assertEqual(
                    self.check()["pins"][self.top.name]["status"], "unsafe_backing_path"
                )

    def test_metadata_failure_and_cycle_block(self) -> None:
        with patch(
            "tools.check_sealed_image_retention.inspect_local_image",
            side_effect=ValueError,
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"], "chain_unverified"
            )
        self.pin.write_text(
            json.dumps(
                {
                    "candidate_path": str(self.top),
                    "sha256": hashlib.sha256(self.top.read_bytes()).hexdigest(),
                    "backing_images": {
                        str(self.top): hashlib.sha256(self.top.read_bytes()).hexdigest()
                    },
                }
            )
        )
        with patch(
            "tools.check_sealed_image_retention.inspect_local_image",
            return_value={
                "backing-filename": str(self.top),
                "backing-filename-format": "qcow2",
            },
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"], "backing_cycle_or_depth"
            )

    def test_malformed_format_metadata_blocks_with_receipt(self) -> None:
        metadata: object
        for metadata in ({"format-specific": None}, {"format-specific": {"data": []}}):
            with (
                self.subTest(metadata=metadata),
                patch(
                    "tools.check_sealed_image_retention.inspect_local_image",
                    return_value=metadata,
                ),
            ):
                result = self.check()
                self.assertEqual(result["status"], "blocked")
                self.assertEqual(
                    result["pins"][self.top.name]["status"], "unsupported_image_layout"
                )

    def test_external_data_flag_rejected_before_qemu(self) -> None:
        from tools.check_sealed_image_retention import inspect_local_image

        self.top.chmod(0o640)
        with self.top.open("r+b") as stream:
            stream.seek(72)
            stream.write((4).to_bytes(8, "big"))
        self.top.chmod(0o440)
        with patch("tools.check_sealed_image_retention.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "unsupported qcow2"):
                inspect_local_image(self.top, "qcow2")
            run.assert_not_called()

    def test_path_swap_during_qemu_inspection_blocks_verification(self) -> None:
        import shutil
        import subprocess

        original_run = subprocess.run
        moved = self.store / "moved.qcow2"
        swapped = False

        def swap_before_qemu(
            args: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            nonlocal swapped
            if args[:2] == ["qemu-img", "info"] and not swapped:
                swapped = True
                self.top.rename(moved)
                shutil.copyfile(moved, self.top)
                self.top.chmod(0o440)
                self.assertIn(f"/proc/self/fd/{kwargs['pass_fds'][0]}", args[-1])
            return original_run(args, **kwargs)

        with patch(
            "tools.check_sealed_image_retention.subprocess.run",
            side_effect=swap_before_qemu,
        ):
            self.assertEqual(self.check()["pins"][self.top.name]["status"], "changed")
        self.assertTrue(swapped)

    def test_mounted_image_requires_declared_bind_source(self) -> None:
        with patch(
            "tools.check_sealed_image_retention.file_mount_options", return_value={"ro"}
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"], "unlisted_bind_source"
            )

    def test_mount_appearing_during_chain_check_blocks_verification(self) -> None:
        calls = 0

        def mount_appears(path: Path) -> set[str] | None:
            nonlocal calls
            if path == self.top:
                calls += 1
                return None if calls == 1 else {"ro"}
            return None

        with patch(
            "tools.check_sealed_image_retention.file_mount_options",
            side_effect=mount_appears,
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"], "mount_changed"
            )

    def test_mounted_backing_file_requires_a_declared_source(self) -> None:
        with patch(
            "tools.check_sealed_image_retention.file_mount_options",
            side_effect=lambda path: {"ro"} if path == self.base else None,
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"],
                "unlisted_backing_bind_source",
            )

    def test_backing_file_mount_appearing_during_inspection_blocks(self) -> None:
        base_reads = 0

        def mount_appears(path: Path) -> set[str] | None:
            nonlocal base_reads
            if path == self.base:
                base_reads += 1
                return None if base_reads == 1 else {"ro"}
            return None

        with patch(
            "tools.check_sealed_image_retention.file_mount_options",
            side_effect=mount_appears,
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"], "backing_mount_changed"
            )

    def test_stacked_mount_requires_every_entry_read_only(self) -> None:
        from tools.check_sealed_image_retention import file_mount_options

        mountpoint = str(self.top)
        entries = (
            f"1 0 0:1 / {mountpoint} ro - ext4 /dev/one ro\n"
            f"2 1 0:2 / {mountpoint} rw - ext4 /dev/two rw\n"
        )
        with patch(
            "tools.check_sealed_image_retention.Path.read_text", return_value=entries
        ):
            options = file_mount_options(self.top)
            if options is None:
                self.fail("the fixture contains two mount entries for the image")
            self.assertNotIn("ro", options)

    def test_stacked_readonly_mounts_cannot_hide_unlisted_bind_source(self) -> None:
        from tools.check_sealed_image_retention import file_mount_options

        mountpoint = str(self.top)
        entries = (
            f"1 0 0:1 / {mountpoint} ro - ext4 /dev/one ro\n"
            f"2 1 0:2 / {mountpoint} ro - ext4 /dev/two ro\n"
        )
        with patch(
            "tools.check_sealed_image_retention.Path.read_text", return_value=entries
        ):
            options = file_mount_options(self.top)
            if options is None:
                self.fail("the fixture contains two mount entries for the image")
            self.assertNotIn("ro", options)

    def test_bind_source_identity_and_mount_mode_are_checked(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        source = Path(temporary.name) / self.top.name
        source.write_bytes(b"unrelated image")
        source.chmod(0o440)
        data = json.loads(self.pin.read_text())
        data["bind_source_path"] = str(source)
        self.pin.write_text(json.dumps(data))
        with (
            patch(
                "tools.check_sealed_image_retention.file_mount_options",
                return_value={"ro"},
            ),
            patch(
                "tools.check_sealed_image_retention.bind_mount_source_matches",
                return_value=True,
            ),
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"], "bind_source_mismatch"
            )
        source.unlink()
        source.hardlink_to(self.top)
        with patch(
            "tools.check_sealed_image_retention.file_mount_options", return_value={"rw"}
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"],
                "bind_source_not_readonly_mounted",
            )
        with patch(
            "tools.check_sealed_image_retention.file_mount_options", return_value=None
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"],
                "bind_source_not_readonly_mounted",
            )
        with (
            patch(
                "tools.check_sealed_image_retention.file_mount_options",
                side_effect=lambda path: {"ro"} if path == self.top else None,
            ),
            patch(
                "tools.check_sealed_image_retention.bind_mount_source_matches",
                return_value=True,
            ),
        ):
            result = self.check([source, source.parent])
        self.assertEqual(result["pins"][self.top.name]["status"], "verified")
        self.assertEqual(
            result["protected_reclaim_targets"], [source.name, source.parent.name]
        )

    def test_bind_mount_root_must_match_exact_manifest_source_path(self) -> None:
        from tools.check_sealed_image_retention import bind_mount_source_matches

        source = Path("/mnt/data/original.qcow2")
        _alias = Path("/mnt/data/alternate-hardlink.qcow2")
        device_mount = {
            "device": "8:1",
            "root": Path("/"),
            "mountpoint": Path("/mnt/data"),
            "options": {"rw"},
        }
        target_alias = {
            "device": "8:1",
            "root": Path("/alternate-hardlink.qcow2"),
            "mountpoint": self.top,
            "options": {"ro"},
        }
        target_source = {
            "device": "8:1",
            "root": Path("/original.qcow2"),
            "mountpoint": self.top,
            "options": {"ro"},
        }
        with patch(
            "tools.check_sealed_image_retention.mount_inventory",
            return_value=[device_mount, target_alias],
        ):
            self.assertFalse(bind_mount_source_matches(self.top, source))
        with patch(
            "tools.check_sealed_image_retention.mount_inventory",
            return_value=[device_mount, target_source],
        ):
            self.assertTrue(bind_mount_source_matches(self.top, source))

    def test_bind_mount_stack_appearing_during_chain_check_blocks_verification(
        self,
    ) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        source = Path(temporary.name) / self.top.name
        source.hardlink_to(self.top)
        data = json.loads(self.pin.read_text())
        data["bind_source_path"] = str(source)
        self.pin.write_text(json.dumps(data))
        top_reads = 0

        def mount_stack_appears(path: Path) -> set[str] | None:
            nonlocal top_reads
            if path == self.top:
                top_reads += 1
                return {"ro"} if top_reads == 1 else set()
            return None

        with (
            patch(
                "tools.check_sealed_image_retention.file_mount_options",
                side_effect=mount_stack_appears,
            ),
            patch(
                "tools.check_sealed_image_retention.bind_mount_source_matches",
                return_value=True,
            ),
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"], "bind_source_changed"
            )

    def test_bind_source_swap_during_chain_check_blocks_verification(self) -> None:
        from tools.check_sealed_image_retention import verify_chain

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        source = Path(temporary.name) / self.top.name
        source.hardlink_to(self.top)
        data = json.loads(self.pin.read_text())
        data["bind_source_path"] = str(source)
        self.pin.write_text(json.dumps(data))

        def swap_source(
            *args: Unpack[tuple[Path, Path, str, object, set[Path]]],
        ) -> str:
            source.unlink()
            source.write_bytes(self.top.read_bytes())
            source.chmod(0o440)
            return verify_chain(*args)

        with (
            patch(
                "tools.check_sealed_image_retention.file_mount_options",
                side_effect=lambda path: {"ro"} if path == self.top else None,
            ),
            patch(
                "tools.check_sealed_image_retention.bind_mount_source_matches",
                return_value=True,
            ),
            patch(
                "tools.check_sealed_image_retention.verify_chain",
                side_effect=swap_source,
            ),
        ):
            self.assertEqual(
                self.check()["pins"][self.top.name]["status"], "bind_source_changed"
            )
