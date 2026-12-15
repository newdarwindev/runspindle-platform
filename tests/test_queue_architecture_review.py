"""An ARM64 negative control must remain outside candidate Strix ownership."""

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import choose_jobs, config
from tools.runner_fleet.queue_architecture_review import review_architecture_exclusion
from tools.runner_fleet.state import State


class ArchitectureReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.cfg = config()
        self.plan = qualification_plan()
        self.campaign_id = "a" * 32
        self.positive_repo = "newdarwindev/runspindle-core"
        self.negative_repo = "newdarwindev/runspindle-host"
        positive_target = self.plan["workload_revisions"][self.positive_repo]
        negative_target = self.plan["workload_revisions"][self.negative_repo]
        self.positive_entry = {
            "repository": "runspindle-core",
            "id": 20,
            "run_id": 10,
            "run_attempt": 1,
            "head_sha": positive_target["sha"],
            "head_repository": self.positive_repo,
            "head_branch": "main",
            "event": "workflow_dispatch",
            "workflow_path": positive_target["workflow_path"],
            "name": "strix-linux-x64",
            "labels": self.cfg["lanes"]["strix-linux-x64"]["labels"],
            "created_at": "2026-12-07T11:55:00Z",
        }
        self.negative_entry = {
            "repository": "runspindle-host",
            "id": 21,
            "run_id": 11,
            "run_attempt": 1,
            "head_sha": negative_target["sha"],
            "head_repository": self.negative_repo,
            "head_branch": "main",
            "event": "workflow_dispatch",
            "workflow_path": negative_target["workflow_path"],
            "name": "macbook-linux-arm64",
            "labels": self.cfg["lanes"]["macbook-linux-arm64"]["labels"],
            "created_at": "2026-12-07T11:55:00Z",
        }
        queue = [self.positive_entry, self.negative_entry]
        selected, cursor = choose_jobs(
            self.cfg, "strix", queue, [], 0, False, candidate_video_workflow=True
        )
        self.assertEqual(selected, [self.positive_entry])
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_selection",
                {
                    "campaign_id": self.campaign_id,
                    "image_sha256": self.plan["image_sha256"],
                    "queue": queue,
                    "selected": selected,
                    "active": [],
                    "cursor_before": 0,
                    "cursor_after_policy": cursor,
                    "reservation": "not_claimed",
                },
            )
        self.event_id = self.state.db.execute(
            "SELECT id FROM events WHERE kind='candidate_selection'"
        ).fetchone()[0]
        resource = self.state.reserve(
            self.positive_entry,
            details={
                "candidate_campaign": self.campaign_id,
                "candidate_sha256": self.plan["image_sha256"],
            },
        )
        self.state.update(resource, "running", runner_id=120)
        self.state.update(resource, "cleaning")
        self.state.update(resource, "destroyed", cleanup_verified=True)
        self.receipt = {
            "resource_id": resource["id"],
            "repository": resource["repository"],
            "requested_job": 20,
            "registered_runner_id": 120,
            "registered_runner_name": resource["runner_name"],
            "actual_claim": {
                key: self.positive_entry[key]
                for key in ("head_branch", "event", "workflow_path", "name", "labels")
            },
        }
        self.campaign = {
            "campaign_id": self.campaign_id,
            "status": "passed",
            "evidence_class": "bounded_candidate_queue_observation",
            "receipts": [self.receipt],
        }
        self.negative_job = {
            "id": 21,
            "name": self.negative_entry["name"],
            "labels": self.negative_entry["labels"],
            "created_at": self.negative_entry["created_at"],
            "status": "queued",
            "runner_id": None,
            "runner_name": None,
        }

    def review(self) -> dict[str, Any]:
        target = self.plan["workload_revisions"][self.negative_repo]
        run = {
            "id": 11,
            "run_attempt": 1,
            "head_sha": target["sha"],
            "head_branch": target["ref"],
            "event": "workflow_dispatch",
            "path": target["workflow_path"],
            "head_repository": {"full_name": self.negative_repo},
        }

        def positive(*_: object, **__: object) -> dict[str, Any]:
            return {
                "status": "eligible_workload_evidence",
                "repository": self.positive_repo,
                "campaign_id": self.campaign_id,
                "image_sha256": self.plan["image_sha256"],
                "runner_id": 120,
                "job_id": 20,
                "run_id": 10,
                "run_attempt": 1,
                "source_sha": self.positive_entry["head_sha"],
                "created_at": self.positive_entry["created_at"],
            }

        def cleanup(*_: object) -> dict[str, Any]:
            return {
                "status": "eligible_cleanup_evidence",
                "repository": self.positive_repo,
                "campaign_id": self.campaign_id,
                "resource_id": self.receipt["resource_id"],
                "runner_id": 120,
            }

        return review_architecture_exclusion(
            self.plan,
            self.campaign,
            self.receipt,
            self.event_id,
            self.negative_repo,
            11,
            1,
            21,
            self.cfg,
            self.directory,
            read_run=lambda *_: run,
            read_jobs=lambda *_: [self.negative_job],
            read_log=lambda *_: b"",
            review_positive=positive,
            review_teardown=cleanup,
        )

    def test_mac_job_excluded_from_candidate_reservation(self) -> None:
        result = self.review()
        self.assertEqual(result["status"], "eligible_architecture_exclusion_evidence")
        self.assertEqual(result["qualification"], "not_claimed")

    def test_candidate_runner_claim_or_changed_labels_blocks(self) -> None:
        self.negative_job["runner_id"] = 120
        self.assertEqual(self.review()["status"], "blocked")
        self.negative_job["runner_id"] = None
        self.negative_job["labels"] = self.positive_entry["labels"]
        self.assertEqual(self.review()["status"], "blocked")

    def test_negative_job_reservation_blocks(self) -> None:
        self.state.update(
            self.state.reserve(
                {"repository": "runspindle-host", "id": 21},
                details={
                    "candidate_campaign": self.campaign_id,
                    "candidate_sha256": self.plan["image_sha256"],
                },
            ),
            "destroyed",
        )
        self.assertEqual(self.review()["status"], "blocked")

    def test_foreign_positive_snapshot_blocks(self) -> None:
        event = self.state.db.execute(
            "SELECT details FROM events WHERE id=?", (self.event_id,)
        ).fetchone()
        details = json.loads(event[0])
        details["queue"][0]["head_repository"] = "foreign/runspindle-core"
        details["selected"][0]["head_repository"] = "foreign/runspindle-core"
        self.state.db.execute(
            "UPDATE events SET details=? WHERE id=?",
            (json.dumps(details), self.event_id),
        )
        self.state.db.commit()
        self.assertEqual(self.review()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
