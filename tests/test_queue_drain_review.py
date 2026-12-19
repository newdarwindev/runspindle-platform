"""Synthetic durable ordering checks for the drain/resume fault cell."""

import hashlib
import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from typing import Any

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_drain_review import review_drain_resume
from tools.runner_fleet.queue_qualification import OBSERVATION_FIELDS
from tools.runner_fleet.state import State


def stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


class DrainReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = State(self.temp.name)
        self.addCleanup(self.state.db.close)
        self.plan = qualification_plan()
        self.cfg = config()
        self.campaign_id = "a" * 32
        self.plan_sha = hashlib.sha256(
            json.dumps(
                {key: self.plan[key] for key in OBSERVATION_FIELDS},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        self.now = time.time()
        self.jobs: list[dict[str, Any]] = []
        for index in (0, 1):
            repository = "runspindle-core" if index == 0 else "runspindle-host"
            target = self.plan["workload_revisions"]["newdarwindev/" + repository]
            self.jobs.append(
                {
                    "repository": repository,
                    "id": index + 41,
                    "run_id": index + 31,
                    "run_attempt": 1,
                    "head_sha": target["sha"],
                    "head_repository": "newdarwindev/" + repository,
                    "head_branch": target["ref"],
                    "event": "workflow_dispatch",
                    "workflow_path": target["workflow_path"],
                    "name": "strix-linux-x64",
                    "labels": self.cfg["lanes"]["strix-linux-x64"]["labels"],
                    "created_at": stamp(self.now - 30),
                }
            )
        first = self.state.reserve(self.jobs[0])
        self.state.update(first, "running")
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_admission_paused",
                {
                    "campaign_id": self.campaign_id,
                    "plan_sha256": self.plan_sha,
                    "image_sha256": self.plan["image_sha256"],
                    "active_resources": 1,
                    "active_resource_ids": [first["id"]],
                },
            )
        self.pause_id = self.state.db.execute("SELECT last_insert_rowid()").fetchone()[
            0
        ]
        self.state.update(first, "destroyed")
        with self.state.transaction():
            self.state._event(None, "candidate_queue_heartbeat", {})
        self.middle_id = self.state.db.execute("SELECT last_insert_rowid()").fetchone()[
            0
        ]
        queued = self.jobs[1] | {
            "status": "queued",
            "runner_id": None,
            "runner_name": None,
        }
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_paused_queue_observed",
                {
                    "campaign_id": self.campaign_id,
                    "image_sha256": self.plan["image_sha256"],
                    "pause_event_id": self.pause_id,
                    "queue": [queued],
                    "active_resource_ids": [],
                },
            )
        self.queue_id = self.state.db.execute("SELECT last_insert_rowid()").fetchone()[
            0
        ]
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_admission_resumed",
                {
                    "campaign_id": self.campaign_id,
                    "plan_sha256": self.plan_sha,
                    "image_sha256": self.plan["image_sha256"],
                    "active_resources": 0,
                    "active_resource_ids": [],
                },
            )
        self.resume_id = self.state.db.execute("SELECT last_insert_rowid()").fetchone()[
            0
        ]
        second = self.state.reserve(self.jobs[1])
        self.state.update(second, "destroyed")
        self.receipts = [
            {
                "resource_id": resource["id"],
                "repository": job["repository"],
                "actual_claim": {
                    key: job[key] for key in job if key != "head_repository"
                },
            }
            for resource, job in ((first, self.jobs[0]), (second, self.jobs[1]))
        ]
        self.campaign = {
            "campaign_id": self.campaign_id,
            "plan_sha256": self.plan_sha,
            "status": "passed",
            "evidence_class": "bounded_candidate_queue_observation",
            "assignment_scope": "repository_queue_not_exact_run",
            "rollout_qualification": "not_claimed",
            "qualified_and_rollback_unchanged": True,
            "service_unchanged": True,
            "drained": True,
            "ready_for_operator_restore": True,
            "execution_controller": {
                "source_sha": self.plan["execution_source_sha"],
                "controller_sha256": self.plan["execution_controller_sha256"],
            },
            "receipts": self.receipts,
        }

    def review(self) -> dict[str, Any]:
        def job(
            _: object,
            __: object,
            receipt: dict[str, Any],
            ___: object,
            ____: object,
            repository: str,
            **_____: object,
        ) -> dict[str, Any]:
            index = self.receipts.index(receipt)
            return {
                "status": "eligible_workload_evidence",
                "campaign_id": self.campaign_id,
                "image_sha256": self.plan["image_sha256"],
                "repository": repository,
                "run_id": receipt["actual_claim"]["run_id"],
                "run_attempt": 1,
                "job_id": receipt["actual_claim"]["id"],
                "runner_id": index + 91,
                "created_at": self.jobs[index]["created_at"],
                "started_at": stamp(self.now - 20 if index == 0 else self.now + 20),
                "completed_at": stamp(self.now + 20 if index == 0 else self.now + 40),
            }

        def cleanup(
            _: object, receipt: dict[str, Any], __: object, owner: str
        ) -> dict[str, Any]:
            index = self.receipts.index(receipt)
            return {
                "status": "eligible_cleanup_evidence",
                "campaign_id": self.campaign_id,
                "resource_id": receipt["resource_id"],
                "runner_id": index + 91,
                "repository": owner + "/" + receipt["repository"],
            }

        return review_drain_resume(
            self.plan,
            self.campaign,
            self.receipts[0],
            self.receipts[1],
            self.pause_id,
            self.queue_id,
            self.resume_id,
            self.cfg,
            self.temp.name,
            review_job=job,
            review_teardown=cleanup,
        )

    def test_exact_pause_queue_resume_is_reviewable(self) -> None:
        self.assertEqual(self.review()["status"], "eligible_drain_resume_evidence")

    def test_intervening_reservation_blocks(self) -> None:
        self.state.db.execute(
            "UPDATE events SET kind='reserved' WHERE id=?", (self.middle_id,)
        )
        self.state.db.commit()
        self.assertEqual(self.review()["status"], "blocked")

    def test_queued_job_and_control_identity_must_match(self) -> None:
        self.campaign["plan_sha256"] = "0" * 64
        self.assertEqual(self.review()["status"], "blocked")
        self.campaign["plan_sha256"] = self.plan_sha
        self.state.db.execute(
            "UPDATE events SET details=? WHERE id=?",
            (
                json.dumps(
                    {
                        "campaign_id": self.campaign_id,
                        "image_sha256": self.plan["image_sha256"],
                        "pause_event_id": self.pause_id,
                        "queue": [],
                        "active_resource_ids": [],
                    }
                ),
                self.queue_id,
            ),
        )
        self.state.db.commit()
        self.assertEqual(self.review()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
