"""Synthetic, read-only cleanup recovery preflight checks."""

import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.candidate import record_cleanup_effect
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_cleanup_recovery_preflight import inspect_cleanup_resume
from tools.runner_fleet.queue_qualification import OBSERVATION_FIELDS
from tools.runner_fleet.state import State


class CleanupResumePreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        for name in ("manager.lock", "direct-admission.lock"):
            (self.directory / name).touch()
        for slot in (0, 1):
            (self.directory / "slots" / str(slot)).mkdir(parents=True)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.plan = qualification_plan()
        self.cfg = config()
        self.campaign_id = "a" * 32
        self.service = {
            "ActiveState": "inactive",
            "SubState": "dead",
            "UnitFileState": "disabled",
        }
        self.state.set("drained", True)
        self.state.set(
            "candidate_campaign_checkpoint",
            {
                "schema_version": 1,
                "phase": "active",
                "campaign_id": self.campaign_id,
                "plan_sha256": hashlib.sha256(
                    json.dumps(
                        {key: self.plan[key] for key in OBSERVATION_FIELDS},
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest(),
                "execution_controller": {
                    "source_sha": self.plan["execution_source_sha"],
                    "controller_sha256": self.plan["execution_controller_sha256"],
                },
                "image_sha256": self.plan["image_sha256"],
                "protected_images": self.plan["qualified_pair_sha256"],
                "service_before": self.service,
                "started_unix": time.time() - 60,
            },
        )
        resource = self.state.reserve(
            {"repository": "runspindle-core", "id": 101},
            details={
                "candidate_campaign": self.campaign_id,
                "candidate_sha256": self.plan["image_sha256"],
                "runner_id": 103,
            },
        )
        target = self.plan["workload_revisions"]["newdarwindev/runspindle-core"]
        self.claim = {
            "id": 102,
            "run_id": 104,
            "run_attempt": 1,
            "status": "completed",
            "conclusion": "success",
            "source_trusted": True,
            "runner_id": 103,
            "runner_name": resource["runner_name"],
            "head_sha": target["sha"],
            "head_branch": target["ref"],
            "workflow_path": target["workflow_path"],
            "event": "workflow_dispatch",
        }
        self.state.update(
            resource,
            "cleaning",
            claimed_job=self.claim,
            cleanup_reason="job success",
            operational_status="passed",
        )
        self.resource = self.state.active()[0]
        self.observed: Callable[[int], dict[str, Any]] = lambda slot: {
            "slot": slot,
            "resource_id": None,
            "ActiveState": "inactive",
            "MainPID": "0",
        }
        self.guest_effect = {
            "slot": self.resource["slot"],
            "runner_id": 103,
            "runner_name": self.resource["runner_name"],
            "observed_guest": self.observed(self.resource["slot"]),
            "slot_empty": True,
        }
        record_cleanup_effect(
            self.state, self.resource, "candidate_guest_destroyed", self.guest_effect
        )
        self.repository = "newdarwindev/runspindle-core"
        target = self.plan["workload_revisions"][self.repository]
        self.workflow_run = {
            "id": 104,
            "run_attempt": 1,
            "status": "completed",
            "head_sha": target["sha"],
            "head_branch": target["ref"],
            "head_repository": {"full_name": self.repository},
            "path": target["workflow_path"],
            "event": "workflow_dispatch",
        }
        self.job = {
            "id": 102,
            "runner_id": 103,
            "runner_name": self.resource["runner_name"],
            "status": "completed",
            "conclusion": "success",
        }

    def inspect(self, *, registered: bool = True) -> dict[str, Any]:
        runner = {"id": 103, "name": self.resource["runner_name"]}
        with (
            patch(
                "tools.runner_fleet.queue_cleanup_recovery_preflight.ROOT",
                self.directory,
            ),
            patch(
                "tools.runner_fleet.queue_cleanup_recovery_preflight.trusted",
                return_value=True,
            ),
        ):
            return inspect_cleanup_resume(
                self.plan,
                self.cfg,
                self.directory,
                inspect_plan=lambda *_: {
                    "status": "plan_inspected",
                    "qualification": "blocked_pending_live_acceptance",
                    "image_sha256": self.plan["image_sha256"],
                    "execution_controller": {
                        "source_sha": self.plan["execution_source_sha"],
                        "controller_sha256": self.plan["execution_controller_sha256"],
                    },
                },
                service_state=lambda *_, **__: "inactive",
                service_details=lambda: self.service,
                observe_slot=self.observed,
                registrations=lambda repo: [runner]
                if registered and repo == self.repository
                else [],
                read_run=lambda *_: self.workflow_run,
                read_jobs=lambda *_: [self.job],
            )

    def test_exact_guest_destroyed_boundary_is_reviewable(self) -> None:
        result = self.inspect()
        self.assertEqual(result["status"], "eligible_for_cleanup_recovery_review")
        self.assertEqual(result["stage"], "candidate_guest_destroyed")
        self.assertEqual(result["runner_admission"], "not_started")

    def test_missing_runner_blocks_guest_destroyed_boundary(self) -> None:
        self.assertIn("inventory differs", self.inspect(registered=False)["reason"])

    def test_partial_guest_cleanup_blocks(self) -> None:
        (self.directory / "slots" / "0" / "disk.qcow2").write_bytes(b"retained")
        self.assertIn("Guest slot", self.inspect()["reason"])

    def test_runner_removed_boundary_is_reviewable(self) -> None:
        record_cleanup_effect(
            self.state,
            self.resource,
            "candidate_runner_removed",
            {
                "repository": "runspindle-core",
                "runner_id": 103,
                "runner_name": self.resource["runner_name"],
                "registration_absent": True,
            },
        )
        result = self.inspect(registered=False)
        self.assertEqual(result["status"], "eligible_for_cleanup_recovery_review")
        self.assertEqual(result["stage"], "candidate_runner_removed")


if __name__ == "__main__":
    unittest.main()
