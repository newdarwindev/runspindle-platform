"""A cleanup cell must bind an independently checked live workload identity."""

import unittest
from typing import Any
from unittest.mock import patch

from tools.runner_fleet.queue_registration_review import review_registration_cleanup


class RegistrationReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.plan = {"repositories": ["newdarwindev/runspindle-core"]}
        self.cfg = {"owner": "newdarwindev"}
        self.campaign = {"campaign_id": "a" * 32}
        self.receipt = {"repository": "runspindle-core", "resource_id": "b" * 32}
        self.workload = {
            "status": "eligible_workload_evidence",
            "repository": "newdarwindev/runspindle-core",
            "campaign_id": "a" * 32,
            "run_id": 1,
            "run_attempt": 1,
            "job_id": 2,
            "runner_id": 3,
        }
        self.cleanup = {
            "status": "eligible_cleanup_evidence",
            "repository": "newdarwindev/runspindle-core",
            "campaign_id": "a" * 32,
            "resource_id": "b" * 32,
            "runner_id": 3,
        }

    def review(self) -> dict[str, Any]:
        with (
            patch(
                "tools.runner_fleet.queue_registration_review.review_workload",
                return_value=self.workload,
            ),
            patch(
                "tools.runner_fleet.queue_registration_review.review_cleanup",
                return_value=self.cleanup,
            ),
        ):
            return review_registration_cleanup(
                self.plan, self.campaign, self.receipt, self.cfg, "/unused"
            )

    def test_matching_independent_sources_are_only_eligible_evidence(self) -> None:
        report = self.review()
        self.assertEqual(report["status"], "eligible_fault_evidence")
        self.assertEqual(report["qualification"], "not_claimed")

    def test_wrong_runner_or_campaign_blocks(self) -> None:
        self.cleanup["runner_id"] = 4
        self.assertEqual(self.review()["status"], "blocked")
        self.cleanup["runner_id"] = 3
        self.cleanup["campaign_id"] = "c" * 32
        self.assertEqual(self.review()["status"], "blocked")

    def test_unattributed_job_or_unverified_teardown_blocks(self) -> None:
        self.workload["status"] = "blocked"
        self.assertEqual(self.review()["status"], "blocked")
        self.workload["status"] = "eligible_workload_evidence"
        self.cleanup["status"] = "blocked"
        self.assertEqual(self.review()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
