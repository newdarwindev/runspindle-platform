"""Two-slot overlap evidence does not claim fairness or image qualification."""

import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_capacity_review import review_capacity_overlap
from tools.runner_fleet.state import State


class CapacityReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.plan = qualification_plan()
        self.campaign_id = "a" * 32
        self.resources = []
        for index, repository in enumerate(("runspindle-core", "runspindle-host")):
            resource = self.state.reserve(
                {"repository": repository, "id": index + 1},
                details={
                    "candidate_campaign": self.campaign_id,
                    "candidate_sha256": self.plan["image_sha256"],
                },
            )
            self.resources.append(resource)
        for index, resource in enumerate(self.resources):
            self.state.update(resource, "running", runner_id=index + 100)
            self.state.update(resource, "running", claimed_job={"id": index + 20})
        for resource in self.resources:
            self.state.update(resource, "cleaning")
            self.state.update(resource, "destroyed", cleanup_verified=True)
        first, second = (
            {"resource_id": resource["id"], "repository": resource["repository"]}
            for resource in self.resources
        )
        self.receipts = first, second
        self.campaign = {
            "campaign_id": self.campaign_id,
            "status": "passed",
            "evidence_class": "bounded_candidate_queue_observation",
            "receipts": list(self.receipts),
        }

    def review(self, *, second_start: str = "2026-12-07T12:00:00Z") -> dict[str, Any]:
        def job(
            _: object,
            __: object,
            receipt: dict[str, Any],
            ___: object,
            ____: object,
            repository: str,
            **_____: object,
        ) -> dict[str, Any]:
            index = next(
                i
                for i, r in enumerate(self.receipts)
                if r["resource_id"] == receipt["resource_id"]
            )
            return {
                "status": "eligible_workload_evidence",
                "repository": repository,
                "campaign_id": self.campaign_id,
                "runner_id": index + 100,
                "run_id": index + 10,
                "run_attempt": 1,
                "job_id": index + 20,
                "started_at": second_start if index else "2026-12-07T12:00:00Z",
                "completed_at": "2026-12-07T12:15:00Z"
                if index
                else "2026-12-07T12:05:00Z",
            }

        def cleanup(
            _: object, receipt: dict[str, Any], __: object, owner: str
        ) -> dict[str, Any]:
            index = next(
                i
                for i, r in enumerate(self.receipts)
                if r["resource_id"] == receipt["resource_id"]
            )
            return {
                "status": "eligible_cleanup_evidence",
                "repository": owner + "/" + receipt["repository"],
                "campaign_id": self.campaign_id,
                "resource_id": receipt["resource_id"],
                "runner_id": index + 100,
            }

        return review_capacity_overlap(
            self.plan,
            self.campaign,
            self.receipts,
            config(),
            self.directory,
            review_job=job,
            review_teardown=cleanup,
        )

    def test_overlap_only_proves_capacity_subcheck(self) -> None:
        result = self.review()
        self.assertEqual(result["status"], "eligible_capacity_overlap_evidence")
        self.assertEqual(result["fairness"], "not_verified")
        self.assertEqual(result["qualification"], "not_claimed")
        self.assertEqual(set(result["slots"]), {0, 1})

    def test_nonoverlapping_guest_events_block(self) -> None:
        first, second = self.resources
        end = self.state.db.execute(
            "SELECT at FROM events WHERE resource=? AND kind='cleaning'", (first["id"],)
        ).fetchone()[0]
        self.state.db.execute(
            "UPDATE events SET at=? WHERE resource=? AND kind='running'",
            (end + 10, second["id"]),
        )
        self.state.db.execute(
            "UPDATE events SET at=? WHERE resource=? AND kind='cleaning'",
            (end + 20, second["id"]),
        )
        self.state.db.commit()
        self.assertEqual(self.review()["status"], "blocked")

    def test_nonoverlapping_github_jobs_block(self) -> None:
        self.assertEqual(
            self.review(second_start="2026-12-07T12:06:00Z")["status"], "blocked"
        )

    def test_running_after_cleanup_blocks(self) -> None:
        self.state.update(self.resources[0], "running", diagnostic_at=1)
        self.assertEqual(self.review()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
