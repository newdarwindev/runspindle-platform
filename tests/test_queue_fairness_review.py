"""A three-job fairness claim needs a real decision and released slot."""

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import choose_jobs, config
from tools.runner_fleet.queue_fairness_review import review_fairness
from tools.runner_fleet.state import State


class FairnessReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.cfg = config()
        self.plan = qualification_plan()
        self.campaign_id = "a" * 32
        repos = ("runspindle-core", "runspindle-host", "runspindle-browser")
        self.queue = [
            {
                "repository": repo,
                "id": index + 20,
                "run_id": index + 10,
                "run_attempt": 1,
                "head_sha": self.plan["workload_revisions"]["newdarwindev/" + repo][
                    "sha"
                ],
                "head_repository": "newdarwindev/" + repo,
                "head_branch": "main",
                "event": "workflow_dispatch",
                "workflow_path": ".github/workflows/fleet-qualification.yml",
                "name": "strix-linux-x64",
                "labels": self.cfg["lanes"]["strix-linux-x64"]["labels"],
                "created_at": "2026-12-07T11:55:00Z",
            }
            for index, repo in enumerate(repos)
        ]
        selected, cursor = choose_jobs(
            self.cfg, "strix", self.queue, [], 0, False, candidate_video_workflow=True
        )
        self.assertEqual(selected, self.queue[:2])
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_selection",
                {
                    "campaign_id": self.campaign_id,
                    "image_sha256": self.plan["image_sha256"],
                    "queue": self.queue,
                    "active": [],
                    "cursor_before": 0,
                    "selected": selected,
                    "cursor_after_policy": cursor,
                    "reservation": "not_claimed",
                },
            )
        self.selection_event_id = self.state.db.execute(
            "SELECT id FROM events WHERE kind='candidate_selection'"
        ).fetchone()[0]
        resources = []
        for item in self.queue[:2]:
            resource = self.state.reserve(
                item,
                details={
                    "candidate_campaign": self.campaign_id,
                    "candidate_sha256": self.plan["image_sha256"],
                },
            )
            self.state.update(resource, "running", runner_id=item["id"] + 100)
            resources.append(resource)
        self.state.update(resources[0], "cleaning")
        self.state.update(resources[0], "destroyed", cleanup_verified=True)
        third = self.state.reserve(
            self.queue[2],
            details={
                "candidate_campaign": self.campaign_id,
                "candidate_sha256": self.plan["image_sha256"],
            },
        )
        resources.append(third)
        self.state.update(resources[1], "cleaning")
        self.state.update(resources[1], "destroyed", cleanup_verified=True)
        self.state.update(third, "running", runner_id=self.queue[2]["id"] + 100)
        self.state.update(third, "cleaning")
        self.state.update(third, "destroyed", cleanup_verified=True)
        first, second, third = (
            {
                "resource_id": resource["id"],
                "repository": item["repository"],
                "requested_job": item["id"],
                "actual_claim": {
                    key: item[key]
                    for key in (
                        "id",
                        "run_id",
                        "run_attempt",
                        "head_sha",
                        "head_branch",
                        "event",
                        "workflow_path",
                        "name",
                        "labels",
                        "created_at",
                    )
                },
            }
            for resource, item in zip(resources, self.queue)
        )
        self.receipts = first, second, third
        self.campaign = {
            "campaign_id": self.campaign_id,
            "receipts": list(self.receipts),
        }

    def review(self) -> dict[str, Any]:
        ids = [r["resource_id"] for r in self.receipts]

        def capacity(*_: object) -> dict[str, Any]:
            return {
                "status": "eligible_capacity_overlap_evidence",
                "campaign_id": self.campaign_id,
                "image_sha256": self.plan["image_sha256"],
                "resource_ids": ids[:2],
                "slots": [0, 1],
                "job_ids": [r["requested_job"] for r in self.receipts[:2]],
            }

        def job(
            _: object,
            __: object,
            receipt: dict[str, Any],
            ___: object,
            ____: object,
            repository: str,
            **_____: object,
        ) -> dict[str, Any]:
            return {
                "status": "eligible_workload_evidence",
                "repository": repository,
                "campaign_id": self.campaign_id,
                "image_sha256": self.plan["image_sha256"],
                "runner_id": receipt["requested_job"] + 100,
            }

        def cleanup(
            _: object, receipt: dict[str, Any], __: object, owner: str
        ) -> dict[str, Any]:
            return {
                "status": "eligible_cleanup_evidence",
                "repository": owner + "/" + receipt["repository"],
                "campaign_id": self.campaign_id,
                "resource_id": receipt["resource_id"],
                "runner_id": receipt["requested_job"] + 100,
            }

        return review_fairness(
            self.plan,
            self.campaign,
            self.receipts,
            self.selection_event_id,
            self.cfg,
            self.directory,
            review_capacity=capacity,
            review_job=job,
            review_teardown=cleanup,
        )

    def test_three_distinct_jobs_after_release_are_evidence_only(self) -> None:
        result = self.review()
        self.assertEqual(result["status"], "eligible_fairness_evidence")
        self.assertEqual(result["qualification"], "not_claimed")
        self.assertEqual([job["job_id"] for job in result["jobs"]], [20, 21, 22])

    def test_changed_policy_choice_blocks(self) -> None:
        event = self.state.db.execute(
            "SELECT details FROM events WHERE id=?", (self.selection_event_id,)
        ).fetchone()
        details = json.loads(event[0])
        details["selected"] = list(reversed(details["selected"]))
        self.state.db.execute(
            "UPDATE events SET details=? WHERE id=?",
            (json.dumps(details), self.selection_event_id),
        )
        self.state.db.commit()
        self.assertEqual(self.review()["status"], "blocked")

    def test_third_reservation_before_release_blocks(self) -> None:
        first = self.receipts[0]["resource_id"]
        self.state.db.execute(
            "UPDATE events SET id=999999 WHERE resource=? AND kind='destroyed'",
            (first,),
        )
        self.state.db.commit()
        self.assertEqual(self.review()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
