"""Negative checks for the direct runner's retained fleet mount guard."""

import tempfile
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tools.runner_fleet.storage_identity import STATE_DIRECTORY, storage_identity


class StorageIdentityTests(unittest.TestCase):
    def test_wrong_state_directory_fails_before_observing_storage(self):
        with self.assertRaisesRegex(ValueError, "Unexpected snapshot destination"):
            storage_identity(Path("/tmp"))

    def test_regular_file_cannot_stand_in_for_fleet_volume(self):
        with tempfile.TemporaryDirectory() as directory:
            fake_volume = Path(directory) / "fleet"
            fake_volume.write_bytes(b"not a block device")
            with patch("tools.runner_fleet.storage_identity.FLEET_LV", fake_volume):
                with self.assertRaisesRegex(ValueError, "Expected fleet block device missing"):
                    storage_identity(STATE_DIRECTORY)


if __name__ == "__main__":
    unittest.main()
