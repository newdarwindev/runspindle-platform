"""Guest loss needs a durable pre-cleanup observation and exact failed job."""

import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.candidate import receipts, record_cleanup_effect
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_guest_loss_review import review_guest_loss
from tools.runner_fleet.state import State


class GuestLossReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.plan = qualification_plan()
        self.cfg = config()
        self.repository = self.cfg["owner"] + "/runspindle-core"
        self.target = self.plan["workload_revisions"][self.repository]
        self.campaign_id = "c" * 32
        resource = self.state.reserve(
            {"repository": "runspindle-core", "id": 100},
            details={
                "candidate_campaign": self.campaign_id,
                "candidate_sha256": self.plan["image_sha256"],
            },
        )
        self.resource_id = resource["id"]
        self.observed_guest = {
            "slot": resource["slot"],
            "resource_id": self.resource_id,
            "ActiveState": "inactive",
            "MainPID": "0",
        }
        self.claim = {
            "id": 101,
            "run_id": 102,
            "run_attempt": 1,
            "head_sha": self.target["sha"],
            "head_branch": self.target["ref"],
            "workflow_path": self.target["workflow_path"],
            "event": "workflow_dispatch",
            "source_trusted": True,
            "status": "in_progress",
            "conclusion": None,
            "runner_id": 103,
            "runner_name": resource["runner_name"],
            "name": "strix-linux-x64",
            "labels": self.cfg["lanes"]["strix-linux-x64"]["labels"],
            "created_at": "2026-12-07T10:00:00Z",
            "started_at": "2026-12-07T10:01:00Z",
            "completed_at": None,
        }
        self.state.update(resource, "running", runner_id=103, claimed_job=self.claim)
        self.state.update(
            resource,
            "running",
            remote_cancellation="not_requested_guest_cleanup_only",
            cancellation_identity_verified=True,
        )
        self.state.update(
            resource,
            "cleaning",
            cleanup_reason="forced guest termination during job",
            operational_status="failed",
            observed_guest=self.observed_guest,
        )
        record_cleanup_effect(
            self.state,
            self.state.active()[0],
            "candidate_guest_destroyed",
            {
                "slot": resource["slot"],
                "runner_id": 103,
                "runner_name": resource["runner_name"],
                "observed_guest": {
                    "slot": resource["slot"],
                    "resource_id": None,
                    "ActiveState": "inactive",
                    "MainPID": "0",
                },
                "slot_empty": True,
            },
        )
        record_cleanup_effect(
            self.state,
            self.state.active()[0],
            "candidate_runner_removed",
            {
                "repository": resource["repository"],
                "runner_id": 103,
                "runner_name": resource["runner_name"],
                "registration_absent": True,
            },
        )
        self.state.update(resource, "destroyed", cleanup_verified=True)
        self.receipt = receipts(self.state, self.campaign_id)[0]
        self.campaign = {
            "status": "blocked",
            "reason": "completed",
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
            "image_preparation": {
                key: self.plan[key]
                for key in (
                    "image_source_sha",
                    "controller_sha256",
                    "recipe_sha256",
                    "tool_closure_sha256",
                )
            },
            "campaign_id": self.campaign_id,
            "receipts": [self.receipt],
        }
        self.workflow_run = {
            "id": 102,
            "run_attempt": 1,
            "head_sha": self.target["sha"],
            "head_branch": self.target["ref"],
            "head_repository": {"full_name": self.repository},
            "path": self.target["workflow_path"],
            "event": "workflow_dispatch",
            "status": "completed",
        }
        self.job = {
            "id": 101,
            "name": "strix-linux-x64",
            "labels": self.claim["labels"],
            "runner_id": 103,
            "runner_name": resource["runner_name"],
            "created_at": self.claim["created_at"],
            "started_at": self.claim["started_at"],
            "completed_at": "2026-12-07T10:03:00Z",
            "status": "completed",
            "conclusion": "failure",
        }
        self.runners: list[dict[str, Any]] = []

    def review(self) -> dict[str, Any]:
        return review_guest_loss(
            self.plan,
            self.campaign,
            self.receipt,
            self.cfg,
            self.directory,
            read_run=lambda *args: self.workflow_run,
            read_jobs=lambda *args: [self.job],
            observe_slot=lambda slot: {
                "slot": slot,
                "resource_id": None,
                "ActiveState": "inactive",
                "MainPID": "0",
            },
            registrations=lambda _: self.runners,
        )

    def test_exact_guest_loss_and_cleanup_are_eligible_only(self) -> None:
        result = self.review()
        self.assertEqual(result["status"], "eligible_guest_loss_evidence")
        self.assertEqual(result["qualification"], "not_claimed")

    def test_successful_job_or_changed_attempt_blocks(self) -> None:
        self.job["conclusion"] = "success"
        self.assertEqual(self.review()["status"], "blocked")
        self.job["conclusion"] = "failure"
        self.workflow_run["run_attempt"] = 2
        self.assertEqual(self.review()["status"], "blocked")

    def test_missing_identity_check_or_active_guest_blocks(self) -> None:
        self.state.update(
            {"id": self.resource_id}, "destroyed", cancellation_identity_verified=False
        )
        self.assertEqual(self.review()["status"], "blocked")
        self.state.update(
            {"id": self.resource_id},
            "destroyed",
            cancellation_identity_verified=True,
            observed_guest={**self.observed_guest, "ActiveState": "active"},
        )
        self.assertEqual(self.review()["status"], "blocked")

    def test_live_runner_registration_blocks(self) -> None:
        self.runners = [{"id": 103, "name": self.receipt["registered_runner_name"]}]
        self.assertEqual(self.review()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
