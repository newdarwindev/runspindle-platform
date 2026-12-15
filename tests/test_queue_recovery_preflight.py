"""Interrupted work is reviewable only with exact ownership and live claim."""

import fcntl
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_qualification import OBSERVATION_FIELDS
from tools.runner_fleet.queue_recovery_preflight import inspect_resume
from tools.runner_fleet.state import State


class RecoveryPreflightTests(unittest.TestCase):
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
        self.repository = self.cfg["owner"] + "/runspindle-core"
        self.campaign_id = "c" * 32
        self.current = time.time()
        observation = {key: self.plan[key] for key in OBSERVATION_FIELDS}
        self.checkpoint = {
            "schema_version": 1,
            "campaign_id": self.campaign_id,
            "phase": "active",
            "plan_sha256": hashlib.sha256(
                json.dumps(observation, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            "execution_controller": {
                "source_sha": self.plan["execution_source_sha"],
                "controller_sha256": self.plan["execution_controller_sha256"],
            },
            "image_sha256": self.plan["image_sha256"],
            "protected_images": self.plan["qualified_pair_sha256"],
            "service_before": {
                "ActiveState": "inactive",
                "SubState": "dead",
                "UnitFileState": "disabled",
            },
            "started_unix": self.current - 60,
            "admission_deadline_unix": self.current
            - 60
            + self.plan["admission_seconds"],
        }
        self.state.set("drained", True)
        self.state.set("candidate_campaign_checkpoint", self.checkpoint)
        self.current_service = self.checkpoint["service_before"].copy()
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
            "head_sha": "a" * 40,
            "head_branch": "main",
            "workflow_path": ".github/workflows/fleet-qualification.yml",
            "event": "workflow_dispatch",
            "status": "in_progress",
            "source_trusted": True,
            "runner_id": 103,
            "runner_name": self.resource["runner_name"],
            "name": "strix-linux-x64",
            "labels": self.cfg["lanes"]["strix-linux-x64"]["labels"],
        }
        self.state.update(
            self.resource,
            "running",
            runner_id=103,
            candidate_job_deadline=self.current + 300,
            claimed_job=self.claim,
        )
        self.workflow_run = {
            "id": 102,
            "run_attempt": 1,
            "head_sha": "a" * 40,
            "head_branch": "main",
            "head_repository": {"full_name": self.repository},
            "path": self.claim["workflow_path"],
            "event": "workflow_dispatch",
            "status": "in_progress",
        }
        self.job = {
            "id": 101,
            "runner_id": 103,
            "runner_name": self.resource["runner_name"],
            "status": "in_progress",
            "name": "strix-linux-x64",
            "labels": self.claim["labels"],
        }
        self.runners = {
            self.repository: [{"id": 103, "name": self.resource["runner_name"]}]
        }

    def inspect(self) -> dict[str, Any]:
        return inspect_resume(
            self.plan,
            self.cfg,
            self.directory,
            inspect_plan=lambda *_: {
                "status": "plan_inspected",
                "qualification": "blocked_pending_live_acceptance",
                "image_sha256": self.plan["image_sha256"],
            },
            service_state=lambda _, **__: "inactive",
            service_details=lambda: self.current_service,
            observe_slot=lambda slot: {
                "slot": slot,
                "resource_id": self.resource["id"]
                if slot == self.resource["slot"]
                else None,
                "ActiveState": "active"
                if slot == self.resource["slot"]
                else "inactive",
                "MainPID": "123" if slot == self.resource["slot"] else "0",
            },
            registrations=lambda repository: self.runners.get(repository, []),
            read_run=lambda *args: self.workflow_run,
            read_jobs=lambda *args: [self.job],
            now=lambda: self.current,
        )

    def test_exact_running_campaign_is_reviewable_without_admission(self) -> None:
        result = self.inspect()
        self.assertEqual(result["status"], "eligible_for_recovery_review")
        self.assertEqual(result["runner_admission"], "not_started")
        self.assertEqual(result["active_resources"], [self.resource["id"]])

    def test_changed_checkpoint_or_guest_blocks(self) -> None:
        self.state.set(
            "candidate_campaign_checkpoint", self.checkpoint | {"phase": "cleaning"}
        )
        self.assertEqual(self.inspect()["status"], "blocked")
        self.state.set("candidate_campaign_checkpoint", self.checkpoint)
        self.state.update(
            self.resource, "running", candidate_job_deadline=self.current - 1
        )
        self.assertEqual(self.inspect()["status"], "blocked")

    def test_changed_service_details_block_recovery(self) -> None:
        self.current_service["UnitFileState"] = "enabled"
        self.assertEqual(self.inspect()["status"], "blocked")

    def test_foreign_reservation_or_runner_blocks(self) -> None:
        self.state.reserve(
            {"repository": "runspindle-platform", "id": 200},
            details={"candidate_campaign": "d" * 32},
        )
        self.assertEqual(self.inspect()["status"], "blocked")
        self.state.update(
            {
                "id": next(
                    r["id"]
                    for r in self.state.active()
                    if r["id"] != self.resource["id"]
                )
            },
            "destroyed",
        )
        self.runners[self.repository].append(
            {"id": 999, "name": "runspindle-fleet-orphan"}
        )
        self.assertEqual(self.inspect()["status"], "blocked")

    def test_busy_lock_or_live_job_change_blocks(self) -> None:
        with (self.directory / "manager.lock").open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.inspect()["status"], "blocked")
            fcntl.flock(stream, fcntl.LOCK_UN)
        self.job["runner_id"] = 999
        self.assertEqual(self.inspect()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
