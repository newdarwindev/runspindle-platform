"""Job sizing keeps SDP guests running and admits only memory that exists."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from tools.runner_fleet.memory import PROFILES, profile, required_gib
from tools.runner_fleet.model import config


class MemoryTests(unittest.TestCase):
    def test_measured_jobs_and_unknown_jobs(self) -> None:
        cases = [
            ("runspindle", "validation / quality", "light"),
            ("runspindle", "validation / rust", "medium"),
            ("runspindle-platform", "validation / component", "medium"),
            ("runspindle-core", "validation / auth_3", "full"),
            ("runspindle-core", "validation / mutation_1", "full"),
            ("runspindle-host", "validation / mutation_2", "medium"),
            ("runspindle", "strix-linux-x64", "medium"),
            ("runspindle-tether", "strix-linux-x64", "medium"),
            ("runspindle-console", "strix-linux-x64", "medium"),
            ("runspindle-core", "strix-linux-x64", "full"),
            ("langfuse-monitor", "strix / synthetic dashboard recording", "full"),
            ("runspindle", "unfamiliar", "full"),
        ]
        for repository, name, expected in cases:
            with self.subTest(repository=repository, name=name):
                self.assertEqual(
                    profile({"repository": repository, "name": name}), expected
                )

    def test_active_headroom_is_charged_without_double_counting_resident_pages(
        self,
    ) -> None:
        active = [{"slot": 0, "details": {"memory_profile": "light"}}]
        reserve = config()["hosts"]["strix"]["reserve_memory_gib"]
        self.assertEqual(reserve, 1)
        self.assertEqual(
            required_gib(
                "light", active, {0: {"MemoryCurrent": str(2 * 1024**3)}}, reserve
            ),
            5,
        )
        self.assertEqual(required_gib("full", active, {0: {}}, reserve), 11)
        self.assertEqual(PROFILES["full"], (6144, 7))

    def test_two_measured_qualification_guests_fit_with_sdp_running(self) -> None:
        active = [{"slot": 0, "details": {"memory_profile": "medium"}}]
        self.assertEqual(
            required_gib(
                "medium", active, {0: {"MemoryCurrent": str(int(2.5 * 1024**3))}}, 1
            ),
            8.5,
        )


if __name__ == "__main__":
    unittest.main()
