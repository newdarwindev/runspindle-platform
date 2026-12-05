"""Pinned host input staging checks, independent of VM execution."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools.runner_fleet.backend import Backend


class OfflineInputsTests(unittest.TestCase):
    def test_wheelhouse_verifies_every_wheel_before_first_transfer(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            good = root / "good-1.0-py3-none-any.whl"
            changed = root / "changed-1.0-py3-none-any.whl"
            good.write_bytes(b"good")
            changed.write_bytes(b"bad")
            manifest = (
                f"{hashlib.sha256(good.read_bytes()).hexdigest()}  {good.name}\n"
                f"{hashlib.sha256(b'original').hexdigest()}  {changed.name}\n"
            ).encode()
            (root / "SHA256SUMS").write_bytes(manifest)
            backend = Backend.__new__(Backend)
            with patch.object(backend, "copy_prepared") as transfer:
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    backend._stage_wheelhouse(
                        {"id": "synthetic"},
                        root,
                        hashlib.sha256(manifest).hexdigest(),
                        "browser-profile",
                    )
                transfer.assert_not_called()

    def test_console_archive_requires_exact_digest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "console-ui-cache-d208a9d3.tar.gz"
            archive.write_bytes(b"changed")
            backend = Backend.__new__(Backend)
            backend.state = SimpleNamespace(directory=root)
            with patch.object(backend, "copy_prepared") as transfer:
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    backend.stage_repository_inputs(
                        {"repository": "runspindle-console"}
                    )
                transfer.assert_not_called()
