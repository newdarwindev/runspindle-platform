from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from tools.strix_custody_preflight import PreflightRejected, check_readiness


class CustodyPreflightTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name).resolve()
        self.dispatcher = self.path / "dispatcher.py"
        self.dispatcher.touch()
        self.image = self.path / "sealed.qcow2"
        self.calls = []
        self.dispatcher_digest = "a" * 64
        self.image_digest = "b" * 64
        self.maintenance = Mock(lock_path=self.path / "custody.lock")
        self.maintenance.locked = self.locked
        self.ledger = Mock()
        self.ledger.all_resources.return_value = []

    @contextmanager
    def locked(self, *, exclusive, participant, participant_path):
        self.assertEqual(
            (exclusive, participant, participant_path),
            (False, "dispatcher", self.dispatcher),
        )
        self.calls.append("locked")
        yield
        self.calls.append("released")

    def hash_file(self, path):
        self.calls.append(path.name)
        return self.dispatcher_digest if path == self.dispatcher else self.image_digest

    def verify(self, maintenance, rows, image, image_sha):
        self.assertIs(maintenance, self.maintenance)
        self.assertEqual((rows, image, image_sha), ([], self.image, "b" * 64))
        self.calls.append("verify")

    def run_preflight(self, *, dispatcher=None, digest=None):
        return check_readiness(
            dispatcher or self.dispatcher, digest or "a" * 64, "b" * 64,
            self.maintenance, self.ledger,
            get_paths=lambda parent, sha: (self.image, None, None),
            hash_file=self.hash_file, verify_admission=self.verify,
        )

    def test_requires_real_admission_and_exact_image_bytes_under_shared_lock(self):
        self.run_preflight()
        self.assertEqual(self.calls, [
            "dispatcher.py", "locked", "verify", "sealed.qcow2",
            "dispatcher.py", "verify", "released",
        ])
        self.assertEqual(self.ledger.all_resources.call_count, 2)

    def test_rejects_bad_input_pin(self):
        with self.assertRaisesRegex(PreflightRejected, "digest_invalid"):
            self.run_preflight(digest="bad")
        self.assertEqual(self.calls, [])

    def test_rejects_symlink(self):
        link = self.path / "other.py"
        link.symlink_to(self.dispatcher)
        with self.assertRaisesRegex(PreflightRejected, "dispatcher_path_not_canonical"):
            self.run_preflight(dispatcher=link)
        self.assertEqual(self.calls, [])

    def test_rejects_changed_dispatcher_before_taking_lock(self):
        self.dispatcher_digest = "c" * 64
        with self.assertRaisesRegex(PreflightRejected, "dispatcher_bytes_differ"):
            self.run_preflight()
        self.assertEqual(self.calls, ["dispatcher.py"])

    def test_existing_custody_rejection_propagates(self):
        self.maintenance.locked = Mock(side_effect=RuntimeError("not attested"))
        with self.assertRaisesRegex(RuntimeError, "not attested"):
            self.run_preflight()
        self.ledger.all_resources.assert_not_called()

    def test_rejects_changed_image_before_second_admission(self):
        self.image_digest = "c" * 64
        with self.assertRaisesRegex(PreflightRejected, "image_bytes_differ"):
            self.run_preflight()
        self.assertEqual(self.calls.count("verify"), 1)

    def test_rejects_dispatcher_drift_during_check(self):
        initial = self.hash_file

        def change_after_image(path):
            result = initial(path)
            if path == self.image:
                self.dispatcher_digest = "c" * 64
            return result

        self.hash_file = change_after_image
        with self.assertRaisesRegex(PreflightRejected, "dispatcher_changed_during_check"):
            self.run_preflight()
        self.assertEqual(self.calls.count("verify"), 1)


if __name__ == "__main__":
    unittest.main()
