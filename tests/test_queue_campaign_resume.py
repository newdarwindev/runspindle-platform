"""Existing-work recovery never admits a fresh runner and retains uncertainty."""

import hashlib
import json
import tempfile
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_campaign_resume import (
    ExistingWorkManager,
    resume_existing_work,
)
from tools.runner_fleet.state import State


class ResumeCampaignTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        for name in ("manager.lock", "direct-admission.lock"):
            (self.directory / name).touch()
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.plan = qualification_plan()
        self.cfg = config()
        self.campaign_id = "c" * 32
        self.service_before = {
            "ActiveState": "inactive",
            "SubState": "dead",
            "UnitFileState": "disabled",
        }
        self.checkpoint = {
            "schema_version": 1,
            "phase": "active",
            "campaign_id": self.campaign_id,
            "started_unix": time.time() - 60,
            "admission_deadline_unix": time.time() + 1140,
            "plan_sha256": "a" * 64,
            "protected_images": self.plan["qualified_pair_sha256"],
            "execution_controller": {
                "source_sha": self.plan["execution_source_sha"],
                "controller_sha256": self.plan["execution_controller_sha256"],
            },
            "service_before": self.service_before,
        }
        self.state.set("drained", True)
        self.state.set("candidate_campaign_checkpoint", self.checkpoint)
        self.resource = self.state.reserve(
            {"repository": "runspindle-core", "id": 100},
            details={
                "candidate_campaign": self.campaign_id,
                "candidate_sha256": self.plan["image_sha256"],
            },
        )
        self.claim = {
            "id": 101,
            "run_id": 102,
            "run_attempt": 1,
            "runner_id": 103,
            "runner_name": self.resource["runner_name"],
            "status": "in_progress",
            "source_trusted": True,
        }
        self.state.update(
            self.resource,
            "running",
            runner_id=103,
            candidate_job_deadline=time.time() + 200,
            claimed_job=self.claim,
        )

    def run_resume(
        self,
        preflight: Callable[..., dict[str, Any]],
        tick: Callable[[ExistingWorkManager], None],
        *,
        direct_state: str = "inactive",
    ) -> dict[str, Any]:
        with (
            patch("tools.runner_fleet.queue_campaign_resume.verify_image"),
            patch(
                "tools.runner_fleet.queue_campaign_resume.verify_executor",
                return_value=self.checkpoint["execution_controller"],
            ),
            patch(
                "tools.runner_fleet.queue_campaign_resume.protected_images",
                return_value=self.checkpoint["protected_images"],
            ),
            patch(
                "tools.runner_fleet.queue_campaign_resume.idle_host",
                return_value=self.service_before,
            ),
            patch(
                "tools.runner_fleet.queue_campaign_resume.live_service",
                return_value=direct_state,
            ),
            patch("tools.runner_fleet.queue_campaign_resume.QueueManager.tick", tick),
        ):
            return resume_existing_work(
                self.plan,
                self.directory,
                acknowledge=True,
                preflight=preflight,
                sleep=lambda _: None,
                budget=lambda _: nullcontext(),
            )

    def test_successful_existing_work_closes_same_campaign_without_admission(
        self,
    ) -> None:
        observed = []

        def preflight(*_: object, **kwargs: object) -> dict[str, Any]:
            observed.append(kwargs.get("_locks_held"))
            return {
                "status": "eligible_for_recovery_review",
                "campaign_id": self.campaign_id,
                "active_resources": [self.resource["id"]],
            }

        def tick(manager: ExistingWorkManager) -> None:
            self.assertFalse(manager.can_admit())
            self.assertEqual(
                manager.state.get("candidate_campaign_checkpoint")["phase"],
                "recovering_work",
            )
            with self.assertRaisesRegex(RuntimeError, "cannot admit"):
                manager.reserve_job({"repository": "runspindle-core", "id": 999})
            resource = manager.state.active()[0]
            manager.state.update(
                resource,
                "destroyed",
                cleanup_verified=True,
                operational_status="passed",
                claimed_job=self.claim
                | {"status": "completed", "conclusion": "success"},
            )

        report = self.run_resume(preflight, tick)
        self.assertEqual(observed, [True])
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["campaign_id"], self.campaign_id)
        self.assertEqual(report["recovery"]["mode"], "existing_work_only")
        self.assertEqual(report["rollout_qualification"], "not_claimed")
        checkpoint = self.state.get("candidate_campaign_checkpoint")
        self.assertEqual(checkpoint["phase"], "closed")
        receipt = self.directory / f"candidate-queue-{self.campaign_id}.json"
        self.assertEqual(
            checkpoint["receipt_sha256"],
            hashlib.sha256(receipt.read_bytes()).hexdigest(),
        )
        events = self.state.db.execute(
            "SELECT details FROM events WHERE kind='candidate_recovery_started'"
        ).fetchall()
        self.assertEqual(len(events), 1)
        self.assertEqual(
            json.loads(events[0][0])["resource_ids"], [self.resource["id"]]
        )
        settled = self.state.db.execute(
            "SELECT details FROM events WHERE kind='candidate_checkpoint_settled'"
        ).fetchall()
        self.assertEqual(len(settled), 1)
        self.assertEqual(json.loads(settled[0][0])["checkpoint"], checkpoint)

    def test_active_direct_service_prevents_recovery_closure(self) -> None:
        def tick(manager: ExistingWorkManager) -> None:
            manager.state.update(
                manager.state.active()[0],
                "destroyed",
                cleanup_verified=True,
                operational_status="passed",
                claimed_job=self.claim
                | {"status": "completed", "conclusion": "success"},
            )

        report = self.run_resume(
            lambda *_, **__: {
                "status": "eligible_for_recovery_review",
                "campaign_id": self.campaign_id,
                "active_resources": [self.resource["id"]],
            },
            tick,
            direct_state="active",
        )
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(
            self.state.get("candidate_campaign_checkpoint")["phase"], "needs_recovery"
        )

    def test_blocked_preflight_or_missing_ack_has_no_effect(self) -> None:
        with self.assertRaisesRegex(ValueError, "acknowledgment required"):
            resume_existing_work(self.plan, self.directory, acknowledge=False)
        report = self.run_resume(
            lambda *_, **__: {"status": "blocked", "reason": "claim changed"},
            lambda manager: self.fail("tick must not run"),
        )
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(
            self.state.get("candidate_campaign_checkpoint")["phase"], "active"
        )

    def test_unresolved_work_keeps_recovery_needed(self) -> None:
        def tick(manager: ExistingWorkManager) -> None:
            manager.state.update(
                manager.state.active()[0],
                "uncertain",
                error="synthetic interrupted work",
            )

        with patch("tools.runner_fleet.queue_campaign_resume.cleanup_campaign"):
            report = self.run_resume(
                lambda *_, **__: {
                    "status": "eligible_for_recovery_review",
                    "campaign_id": self.campaign_id,
                    "active_resources": [self.resource["id"]],
                },
                tick,
            )
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["ready_for_operator_restore"])
        self.assertEqual(
            self.state.get("candidate_campaign_checkpoint")["phase"], "needs_recovery"
        )


if __name__ == "__main__":
    unittest.main()
