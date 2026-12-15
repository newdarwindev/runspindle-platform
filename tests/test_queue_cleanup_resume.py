"""Synthetic cleanup recovery does not replay guest destruction or admit work."""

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
from tools.runner_fleet.candidate import record_cleanup_effect
from tools.runner_fleet.queue_campaign_resume import ExistingWorkManager
from tools.runner_fleet.queue_cleanup_resume import resume_cleanup
from tools.runner_fleet.state import State


class CleanupResumeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        for name in ("manager.lock", "direct-admission.lock"):
            (self.directory / name).touch()
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.plan = qualification_plan()
        self.campaign_id = "a" * 32
        self.service = {
            "ActiveState": "inactive",
            "SubState": "dead",
            "UnitFileState": "disabled",
        }
        self.checkpoint = {
            "schema_version": 1,
            "phase": "active",
            "campaign_id": self.campaign_id,
            "started_unix": time.time() - 60,
            "plan_sha256": "b" * 64,
            "protected_images": self.plan["qualified_pair_sha256"],
            "execution_controller": {
                "source_sha": self.plan["execution_source_sha"],
                "controller_sha256": self.plan["execution_controller_sha256"],
            },
            "service_before": self.service,
        }
        self.state.set("drained", True)
        self.state.set("candidate_campaign_checkpoint", self.checkpoint)
        resource = self.state.reserve(
            {"repository": "runspindle-core", "id": 11},
            details={
                "candidate_campaign": self.campaign_id,
                "candidate_sha256": self.plan["image_sha256"],
                "runner_id": 13,
            },
        )
        self.claim = {
            "id": 12,
            "run_id": 14,
            "run_attempt": 1,
            "status": "completed",
            "conclusion": "success",
            "source_trusted": True,
            "runner_id": 13,
            "runner_name": resource["runner_name"],
        }
        self.state.update(
            resource,
            "cleaning",
            claimed_job=self.claim,
            operational_status="passed",
            cleanup_reason="job success",
        )
        self.resource = self.state.active()[0]
        record_cleanup_effect(
            self.state,
            self.resource,
            "candidate_guest_destroyed",
            {
                "slot": self.resource["slot"],
                "runner_id": 13,
                "runner_name": self.resource["runner_name"],
                "observed_guest": {
                    "slot": self.resource["slot"],
                    "resource_id": None,
                    "ActiveState": "inactive",
                    "MainPID": "0",
                },
                "slot_empty": True,
            },
        )

    def preflight(self, *_: object, **kwargs: object) -> dict[str, Any]:
        self.assertTrue(kwargs["_locks_held"])
        return {
            "status": "eligible_for_cleanup_recovery_review",
            "campaign_id": self.campaign_id,
            "resource_id": self.resource["id"],
            "stage": "candidate_guest_destroyed",
            "slot": self.resource["slot"],
            "runner_id": 13,
            "runner_name": self.resource["runner_name"],
            "checkpoint_phase_before": "active",
        }

    def run_resume(
        self,
        *,
        remove: Callable[[ExistingWorkManager, dict[str, Any]], None] | None = None,
        preflight: Callable[..., dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        def removed(manager: ExistingWorkManager, resource: dict[str, Any]) -> None:
            self.assertFalse(manager.can_admit())
            with self.assertRaisesRegex(RuntimeError, "cannot admit"):
                manager.reserve_job({"repository": "runspindle-core", "id": 999})
            record_cleanup_effect(
                manager.state,
                resource,
                "candidate_runner_removed",
                {
                    "repository": resource["repository"],
                    "runner_id": 13,
                    "runner_name": resource["runner_name"],
                    "registration_absent": True,
                },
            )

        with (
            patch(
                "tools.runner_fleet.queue_cleanup_resume.ExistingWorkManager.remove_registration",
                autospec=True,
                side_effect=remove or removed,
            ),
            patch(
                "tools.runner_fleet.queue_cleanup_resume.CandidateBackend.destroy"
            ) as destroy,
            patch("tools.runner_fleet.queue_cleanup_resume.verify_image"),
            patch(
                "tools.runner_fleet.queue_cleanup_resume.verify_executor",
                return_value=self.checkpoint["execution_controller"],
            ),
            patch(
                "tools.runner_fleet.queue_cleanup_resume.protected_images",
                return_value=self.checkpoint["protected_images"],
            ),
            patch(
                "tools.runner_fleet.queue_cleanup_resume.idle_host",
                return_value=self.service,
            ),
            patch(
                "tools.runner_fleet.queue_cleanup_resume.live_service",
                return_value="inactive",
            ),
        ):
            report = resume_cleanup(
                self.plan,
                self.directory,
                acknowledge=True,
                budget=lambda _: nullcontext(),
                preflight=preflight or self.preflight,
            )
            destroy.assert_not_called()
            return report

    def test_recovery_finishes_existing_registration_only(self) -> None:
        report = self.run_resume()
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["recovery"]["mode"], "cleanup_existing_only")
        self.assertEqual(report["rollout_qualification"], "not_claimed")
        self.assertEqual(self.state.active(), [])
        checkpoint = self.state.get("candidate_campaign_checkpoint")
        self.assertEqual(checkpoint["phase"], "closed")
        receipt = self.directory / f"candidate-queue-{self.campaign_id}.json"
        self.assertEqual(
            checkpoint["receipt_sha256"],
            hashlib.sha256(receipt.read_bytes()).hexdigest(),
        )
        events = self.state.db.execute(
            "SELECT details FROM events WHERE kind='candidate_cleanup_recovery_started'"
        ).fetchall()
        self.assertEqual(len(events), 1)
        self.assertEqual(
            json.loads(events[0][0])["stage_before"], "candidate_guest_destroyed"
        )

    def test_blocked_preflight_or_missing_ack_makes_no_change(self) -> None:
        with self.assertRaisesRegex(ValueError, "acknowledgment required"):
            resume_cleanup(self.plan, self.directory, acknowledge=False)
        report = self.run_resume(
            preflight=lambda *_, **__: {"status": "blocked", "reason": "changed"}
        )
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(
            self.state.get("candidate_campaign_checkpoint")["phase"], "active"
        )

    def test_failed_runner_removal_retains_recovery_needed(self) -> None:
        def fails(*_: object) -> None:
            raise RuntimeError("runner uncertain")

        report = self.run_resume(remove=fails)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(
            self.state.get("candidate_campaign_checkpoint")["phase"], "needs_recovery"
        )
        self.assertEqual(self.state.active()[0]["phase"], "cleaning")
        self.assertFalse(
            (self.directory / f"candidate-queue-{self.campaign_id}.json").exists()
        )

    def test_already_recorded_runner_removal_is_not_replayed(self) -> None:
        record_cleanup_effect(
            self.state,
            self.resource,
            "candidate_runner_removed",
            {
                "repository": self.resource["repository"],
                "runner_id": 13,
                "runner_name": self.resource["runner_name"],
                "registration_absent": True,
            },
        )

        def ready(*_: object, **kwargs: object) -> dict[str, Any]:
            return self.preflight(*_, **kwargs) | {"stage": "candidate_runner_removed"}

        report = self.run_resume(
            remove=lambda *_: self.fail("runner removal must not repeat"),
            preflight=ready,
        )
        self.assertEqual(report["status"], "passed")


if __name__ == "__main__":
    unittest.main()
