import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from tools.check_sealed_image_retention import check


class SealedImageRetention(unittest.TestCase):
    def setUp(self) -> None:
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
            "unreadable",
        )

    def test_wrong_store_and_duplicate_manifest_rejected(self) -> None:
        with self.assertRaises(ValueError):
            check(self.store, [self.pin, self.pin], [])
        path = self.store / "other"
        path.mkdir()
        with self.assertRaises(ValueError):
            check(path, [self.pin], [])
