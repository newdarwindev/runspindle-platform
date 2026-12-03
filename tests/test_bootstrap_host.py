"""The installed controller must retain every file in its source binding."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.runner_fleet import bootstrap_host
from tools.runner_fleet.identity import binding


class BootstrapHostTests(unittest.TestCase):
    def test_install_controller_preserves_source_binding(self) -> None:
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temporary:
            installed = Path(temporary) / "installed"
            with (
                patch.object(bootstrap_host, "SOURCE", source),
                patch.object(bootstrap_host, "CODE", installed),
            ):
                bootstrap_host.install_controller()
            self.assertEqual(binding(installed), binding(source))
            self.assertEqual(
                (installed / "requirements-quality.txt").read_bytes(),
                (source / "requirements-quality.txt").read_bytes(),
            )


if __name__ == "__main__":
    unittest.main()
