"""Synthetic evidence checks for restart between two cleanup effects."""

import hashlib
import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.candidate import record_cleanup_effect
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_qualification import OBSERVATION_FIELDS
from tools.runner_fleet.queue_restart_cleanup_review import review_restart_cleanup
from tools.runner_fleet.state import State


class RestartCleanupReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.plan = qualification_plan()
        self.cfg = config()
        self.campaign_id = "a" * 32
        self.repository = "newdarwindev/runspindle-core"
        self.plan_sha = hashlib.sha256(
            json.dumps(
                {key: self.plan[key] for key in OBSERVATION_FIELDS},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        self.started = time.time() - 30
        resource = self.state.reserve(
            {"repository": "runspindle-core", "id": 17},
            details={
                "candidate_campaign": self.campaign_id,
                "candidate_sha256": self.plan["image_sha256"],
                "runner_id": 20,
            },
        )
        self.resource_id = resource["id"]
        self.state.update(resource, "running")
        self.state.update(
            resource,
            "cleaning",
            cleanup_reason="job success",
            operational_status="passed",
        )
        resource = self.state.active()[0]
        record_cleanup_effect(
            self.state,
            resource,
            "candidate_guest_destroyed",
            {
                "slot": resource["slot"],
                "runner_id": 20,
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
        with self.state.transaction():
            self.state._event(
                self.resource_id,
                "candidate_cleanup_hold_started",
                {
                    "campaign_id": self.campaign_id,
                    "seconds": 60,
                    "stage": "candidate_guest_destroyed",
                },
            )
        self.recovery_at = time.time()
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_cleanup_recovery_started",
                {
                    "campaign_id": self.campaign_id,
                    "resource_id": self.resource_id,
                    "stage_before": "candidate_guest_destroyed",
                    "mode": "cleanup_existing_only",
                    "checkpoint_phase_before": "active",
                    "at": self.recovery_at,
                },
            )
        record_cleanup_effect(
            self.state,
            resource,
            "candidate_runner_removed",
            {
                "repository": resource["repository"],
                "runner_id": 20,
                "runner_name": resource["runner_name"],
                "registration_absent": True,
            },
        )
        self.state.update(resource, "destroyed", cleanup_verified=True)
        self.receipt = {
            "resource_id": self.resource_id,
            "repository": "runspindle-core",
        }
        self.campaign: dict[str, Any] = {
            "campaign_id": self.campaign_id,
            "receipts": [self.receipt],
            "status": "passed",
            "reason": "recovered_cleanup",
            "plan_sha256": self.plan_sha,
            "checkpoint_started_unix": self.started,
            "ready_for_operator_restore": True,
            "qualified_and_rollback_unchanged": True,
            "service_unchanged": True,
            "drained": True,
            "rollout_qualification": "not_claimed",
            "recovery": {
                "mode": "cleanup_existing_only",
                "resource_id": self.resource_id,
                "stage_before": "candidate_guest_destroyed",
                "checkpoint_phase_before": "active",
                "started_unix": self.recovery_at,
            },
        }
        path = self.directory / f"candidate-queue-{self.campaign_id}.json"
        path.write_text(json.dumps(self.campaign))
        settled = {
            "phase": "closed",
            "campaign_id": self.campaign_id,
            "plan_sha256": self.plan_sha,
            "image_sha256": self.plan["image_sha256"],
            "protected_images": self.plan["qualified_pair_sha256"],
            "execution_controller": {
                "source_sha": self.plan["execution_source_sha"],
                "controller_sha256": self.plan["execution_controller_sha256"],
            },
            "started_unix": self.started,
            "recovery_started_unix": self.recovery_at,
            "receipt_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        self.state.set("candidate_campaign_checkpoint", settled)
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_checkpoint_settled",
                {
                    "campaign_id": self.campaign_id,
                    "checkpoint": settled,
                },
            )
        log_dir = self.directory / "candidate-process-logs" / ("trial-" + "b" * 32)
        log_dir.mkdir(parents=True)
        self.before = self.write_log(
            log_dir / "before.log",
            {
                "kind": "start",
                "pid": 1001,
                "campaign_id": self.campaign_id,
                "plan_sha256": self.plan_sha,
                "started_unix": self.started,
            },
        )
        self.after = self.write_log(
            log_dir / "after.log",
            {
                "kind": "cleanup_resume",
                "pid": 1002,
                "campaign_id": self.campaign_id,
                "resource_id": self.resource_id,
                "stage_before": "candidate_guest_destroyed",
                "started_unix": self.recovery_at,
            },
        )
        self.job = {
            "status": "eligible_workload_evidence",
            "repository": self.repository,
            "campaign_id": self.campaign_id,
            "runner_id": 20,
            "run_id": 18,
            "run_attempt": 1,
            "job_id": 19,
            "completed_at": datetime.fromtimestamp(
                self.started + 5, timezone.utc
            ).isoformat(),
        }
        self.cleanup = {
            "status": "eligible_cleanup_evidence",
            "repository": self.repository,
            "campaign_id": self.campaign_id,
            "resource_id": self.resource_id,
            "runner_id": 20,
        }

    @staticmethod
    def write_log(path: Path, marker: dict[str, Any]) -> dict[str, Any]:
        path.write_text("RUNSPINDLE_CANDIDATE_EVENT " + json.dumps(marker) + "\n")
        return {
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "size": path.stat().st_size,
        }

    def review(self) -> dict[str, Any]:
        with (
            patch(
                "tools.runner_fleet.queue_restart_cleanup_review.review_workload",
                return_value=self.job,
            ),
            patch(
                "tools.runner_fleet.queue_restart_cleanup_review.review_cleanup",
                return_value=self.cleanup,
            ),
        ):
            return review_restart_cleanup(
                self.plan,
                self.campaign,
                self.receipt,
                self.before,
                self.after,
                self.cfg,
                self.directory,
            )

    def test_split_cleanup_effects_are_eligible_evidence_only(self) -> None:
        result = self.review()
        self.assertEqual(result["status"], "eligible_restart_cleanup_evidence")
        self.assertEqual(result["qualification"], "not_claimed")

    def test_job_must_finish_before_guest_teardown(self) -> None:
        self.job["completed_at"] = datetime.fromtimestamp(
            time.time() + 1,
            timezone.utc,
        ).isoformat()
        self.assertIn("did not cross", self.review()["reason"])

    def test_same_process_marker_blocks(self) -> None:
        self.after = self.write_log(
            Path(self.after["path"]),
            {
                "kind": "cleanup_resume",
                "pid": 1001,
                "campaign_id": self.campaign_id,
                "resource_id": self.resource_id,
                "stage_before": "candidate_guest_destroyed",
                "started_unix": self.recovery_at,
            },
        )
        self.assertIn("Distinct cleanup", self.review()["reason"])

    def test_wrong_recovery_stage_blocks(self) -> None:
        self.campaign["recovery"]["stage_before"] = "candidate_runner_removed"
        self.assertIn("Single recovered cleanup", self.review()["reason"])

    def test_missing_explicit_hold_blocks(self) -> None:
        self.state.db.execute(
            "DELETE FROM events WHERE resource=? AND kind='candidate_cleanup_hold_started'",
            (self.resource_id,),
        )
        self.state.db.commit()
        self.assertIn("Unique candidate_cleanup_hold_started", self.review()["reason"])

    def test_duplicate_runner_effect_blocks(self) -> None:
        with self.state.transaction():
            self.state._event(
                self.resource_id,
                "candidate_runner_removed",
                {
                    "repository": "runspindle-core",
                    "runner_id": 20,
                },
            )
        self.assertIn("Unique candidate_runner_removed", self.review()["reason"])


if __name__ == "__main__":
    unittest.main()
