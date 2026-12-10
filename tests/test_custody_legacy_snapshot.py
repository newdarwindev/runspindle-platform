"""A genuine snapshot cannot mask drift at the actual legacy source path."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest

from tools.runner_fleet.custody_coexistence import BootstrapRefused, verify_current_v1


class LegacySnapshotTests(unittest.TestCase):
    def test_exact_original_refuses_drift_and_alias(self):
        with tempfile.TemporaryDirectory() as d:
            live, snapshot = Path(d) / "original.py", Path(d) / "copy.py"
            raw = b"# real fixture predecessor\n"
            for p in (live, snapshot):
                p.write_bytes(raw)
            pin = sha256(raw).hexdigest()
            self.assertEqual(verify_current_v1(live, snapshot, pin), snapshot.read_bytes())
            with self.assertRaisesRegex(BootstrapRefused, "legacy_live_alias"):
                verify_current_v1(snapshot, snapshot, pin)
            live.write_bytes(b"drift")
            with self.assertRaisesRegex(BootstrapRefused, "legacy_live_dispatcher_drift"):
                verify_current_v1(live, snapshot, pin)
