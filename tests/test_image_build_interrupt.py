"""Exercise image build interruption against a temporary fleet ledger only."""

import signal
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tools.runner_fleet.build_image import BuildInterrupted, preserve_interrupted_build
from tools.runner_fleet.state import State


class ImageBuildInterruptTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = State(Path(directory.name))
        self.addCleanup(self.state.db.close)
        self.attempt = "synthetic-attempt"
        self.source = "a" * 40

    def reserve(self, attempt: str) -> dict[str, Any]:
        return self.state.reserve(
            {"repository": "runspindle-platform", "id": -2, "head_sha": self.source},
            details={"image_build_attempt": attempt},
        )

    def test_signal_after_reservation_commit_keeps_exact_reservation(self) -> None:
        foreign = self.state.reserve(
            {"repository": "synthetic-foreign", "id": -2, "head_sha": self.source},
            details={"image_build_attempt": "foreign"},
        )
        previous = signal.getsignal(signal.SIGTERM)
        with (
            self.state.lock(),
            self.assertRaises(BuildInterrupted) as raised,
            preserve_interrupted_build(self.state, self.attempt),
        ):
            self.reserve(self.attempt)
            signal.raise_signal(signal.SIGTERM)
            self.fail("build must not continue")
        self.assertEqual(raised.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
        rows = {row["details"]["image_build_attempt"]: row for row in self.state.active()}
        self.assertEqual(rows["foreign"], foreign)
        stopped = rows[self.attempt]
        self.assertEqual(stopped["phase"], "uncertain")
        self.assertEqual(stopped["details"]["build_signal"], "SIGTERM")
        self.assertEqual(stopped["details"]["requested_source"]["head_sha"], self.source)

    def test_error_preserves_receipt_and_omits_raw_failure_detail(self) -> None:
        receipt = self.state.directory / "fixture-receipt.json"
        fixture = b'{"fixture":"review bytes"}'
        receipt.write_bytes(fixture)
        with (
            self.state.lock(),
            self.assertRaisesRegex(RuntimeError, "synthetic private detail"),
            preserve_interrupted_build(self.state, self.attempt),
        ):
            self.reserve(self.attempt)
            raise RuntimeError("synthetic private detail")
        (row,) = self.state.active()
        self.assertEqual(row["phase"], "uncertain")
        self.assertEqual(row["details"]["build_failure"], "RuntimeError")
        self.assertNotIn("synthetic private detail", repr(row))
        self.assertEqual(receipt.read_bytes(), fixture)

    def test_completed_build_is_not_resurrected(self) -> None:
        with (
            self.state.lock(),
            self.assertRaises(BuildInterrupted),
            preserve_interrupted_build(self.state, self.attempt),
        ):
            row = self.reserve(self.attempt)
            self.state.update(row, "destroyed", cleanup_verified=True)
            signal.raise_signal(signal.SIGHUP)
        self.assertEqual(self.state.active(), [])

    def test_no_reservation_means_no_mutation(self) -> None:
        with (
            self.state.lock(),
            self.assertRaises(BuildInterrupted),
            preserve_interrupted_build(self.state, self.attempt),
        ):
            signal.raise_signal(signal.SIGINT)
        self.assertEqual(self.state.active(), [])

    def test_ledger_write_failure_preserves_original_exit_and_reservation(self) -> None:
        with (
            self.state.lock(),
            patch.object(self.state, "update", side_effect=OSError),
            self.assertRaises(BuildInterrupted) as raised,
            preserve_interrupted_build(self.state, self.attempt),
        ):
            self.reserve(self.attempt)
            signal.raise_signal(signal.SIGTERM)
        self.assertEqual(raised.exception.code, 128 + signal.SIGTERM)
        (row,) = self.state.active()
        self.assertEqual(row["phase"], "reserved")
