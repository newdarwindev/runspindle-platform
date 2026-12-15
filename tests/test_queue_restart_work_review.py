"""Synthetic restart evidence checks; no real guest, service or GitHub work."""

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
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_qualification import OBSERVATION_FIELDS
from tools.runner_fleet.queue_restart_work_review import review_restart_work
from tools.runner_fleet.state import State


class RestartWorkReviewTests(unittest.TestCase):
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
            },
        )
        self.resource_id = resource["id"]
        self.claim = {
            "id": 19,
            "run_id": 18,
            "run_attempt": 1,
            "runner_id": 20,
            "runner_name": resource["runner_name"],
            "status": "in_progress",
            "source_trusted": True,
        }
        self.state.update(resource, "running", runner_id=20, claimed_job=self.claim)
        self.recovery_at = time.time()
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_recovery_started",
                {
                    "campaign_id": self.campaign_id,
                    "resource_ids": [self.resource_id],
                    "mode": "existing_work_only",
                    "at": self.recovery_at,
                },
            )
        self.state.update(resource, "cleaning")
        self.state.update(resource, "destroyed", cleanup_verified=True)
        self.receipt = {
            "resource_id": self.resource_id,
            "repository": "runspindle-core",
        }
        self.campaign = {
            "campaign_id": self.campaign_id,
            "receipts": [self.receipt],
            "status": "passed",
            "reason": "recovered_existing_work",
            "plan_sha256": self.plan_sha,
            "checkpoint_started_unix": self.started,
            "ready_for_operator_restore": True,
            "qualified_and_rollback_unchanged": True,
            "service_unchanged": True,
            "drained": True,
            "rollout_qualification": "not_claimed",
            "recovery": {
                "mode": "existing_work_only",
                "resource_ids": [self.resource_id],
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
                "kind": "resume",
                "pid": 1002,
                "campaign_id": self.campaign_id,
                "resource_ids": [self.resource_id],
                "started_unix": self.recovery_at,
            },
        )
        before = datetime.fromtimestamp(self.recovery_at - 5, timezone.utc)
        after = datetime.fromtimestamp(self.recovery_at + 5, timezone.utc)
        self.job = {
            "status": "eligible_workload_evidence",
            "repository": self.repository,
            "campaign_id": self.campaign_id,
            "runner_id": 20,
            "run_id": 18,
            "run_attempt": 1,
            "job_id": 19,
            "started_at": before.isoformat(),
            "completed_at": after.isoformat(),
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
                "tools.runner_fleet.queue_restart_work_review.review_workload",
                return_value=self.job,
            ),
            patch(
                "tools.runner_fleet.queue_restart_work_review.review_cleanup",
                return_value=self.cleanup,
            ),
        ):
            return review_restart_work(
                self.plan,
                self.campaign,
                self.receipt,
                self.before,
                self.after,
                self.cfg,
                self.directory,
            )

    def test_exact_restart_and_same_job_are_eligible_evidence_only(self) -> None:
        report = self.review()
        self.assertEqual(report["status"], "eligible_restart_work_evidence")
        self.assertEqual(report["qualification"], "not_claimed")
        self.assertEqual(report["job_id"], 19)

    def test_later_campaign_does_not_erase_prior_settlement(self) -> None:
        self.state.set(
            "candidate_campaign_checkpoint",
            {
                "phase": "closed",
                "campaign_id": "c" * 32,
            },
        )
        self.assertEqual(self.review()["status"], "eligible_restart_work_evidence")

    def test_job_must_span_recovery(self) -> None:
        self.job["completed_at"] = datetime.fromtimestamp(
            self.recovery_at - 1,
            timezone.utc,
        ).isoformat()
        self.assertIn("span recovery", self.review()["reason"])

    def test_changed_process_log_blocks(self) -> None:
        path = Path(self.before["path"])
        path.write_text(path.read_text() + "changed\n")
        self.assertIn("log unavailable or changed", self.review()["reason"])

    def test_same_process_marker_blocks(self) -> None:
        self.after = self.write_log(
            Path(self.after["path"]),
            {
                "kind": "resume",
                "pid": 1001,
                "campaign_id": self.campaign_id,
                "resource_ids": [self.resource_id],
                "started_unix": self.recovery_at,
            },
        )
        self.assertIn("Distinct original", self.review()["reason"])

    def test_extra_recovery_event_blocks(self) -> None:
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_recovery_started",
                {
                    "campaign_id": self.campaign_id,
                    "resource_ids": [self.resource_id],
                    "mode": "existing_work_only",
                    "at": self.recovery_at,
                },
            )
        self.assertIn("Unique durable", self.review()["reason"])

    def test_log_paths_must_share_private_trial(self) -> None:
        self.after = self.after | {"path": str(self.directory / "after.log")}
        self.assertIn("outside one private trial", self.review()["reason"])


if __name__ == "__main__":
    unittest.main()
