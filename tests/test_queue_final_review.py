"""Final review eligibility requires a full live matrix and idle host."""

import fcntl
import tempfile
import unittest
from pathlib import Path
from typing import Any

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_acceptance import plan_id, workload_scenarios
from tools.runner_fleet.queue_final_review import review_final_gate
from tools.runner_fleet.queue_qualification import FAULT_SCENARIOS
from tools.runner_fleet.state import State


class FinalReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.state.set("drained", True)
        for name in ("manager.lock", "direct-admission.lock"):
            (self.directory / name).touch()
        self.plan = qualification_plan()
        self.cfg = config()
        self.selection = {
            "schema_version": 11,
            "plan_id": plan_id(self.plan),
            "image_sha256": self.plan["image_sha256"],
            "workloads": [],
            "faults": [],
        }
        self.image = {
            "status": "plan_inspected",
            "qualification": "blocked_pending_live_acceptance",
            "image_sha256": self.plan["image_sha256"],
        }
        self.source: dict[str, Any] = {
            "status": "source_preflight_passed",
            "checks": [
                {
                    "repository": repository,
                    "status": "source_preflight_passed",
                    "sha": self.plan["workload_revisions"][repository]["sha"],
                    "ref": self.plan["workload_revisions"][repository]["ref"],
                    "workflow_paths": [
                        self.plan["workload_revisions"][repository]["workflow_path"]
                    ],
                }
                for repository in self.plan["repositories"]
            ],
        }
        self.ledger: dict[str, Any] = {
            "status": "blocked",
            "qualification": "not_claimed",
            "plan_id": plan_id(self.plan),
            "image_sha256": self.plan["image_sha256"],
            "workload_status": "eligible",
            "fault_status": "eligible",
            "workloads": [
                {"scenario": scenario, "status": "eligible_workload_evidence"}
                for scenario in workload_scenarios(self.plan)
            ],
            "faults": [
                {"scenario": scenario, "status": "eligible_fault_evidence"}
                for scenario in FAULT_SCENARIOS
            ],
        }
        self.runners: list[dict[str, Any]] = []

    def review(self) -> dict[str, Any]:
        return review_final_gate(
            self.plan,
            self.selection,
            self.cfg,
            self.directory,
            inspect_plan=lambda *_: self.image.copy(),
            inspect_source=lambda *_: self.source.copy(),
            review_ledger=lambda *_: self.ledger.copy(),
            service_state=lambda _, **__: "inactive",
            observe_slot=lambda slot: {
                "slot": slot,
                "resource_id": None,
                "ActiveState": "inactive",
                "MainPID": "0",
            },
            registrations=lambda _: self.runners,
        )

    def test_complete_matrix_and_idle_host_are_review_eligible_only(self) -> None:
        result = self.review()
        self.assertEqual(result["status"], "eligible_for_owner_image_review")
        self.assertEqual(result["qualification"], "not_claimed")
        self.assertEqual(result["promotion"], "not_authorized")
        self.assertEqual(result["workload_count"], 12)
        self.assertEqual(result["fault_count"], 10)

    def test_missing_fault_or_runner_registration_blocks(self) -> None:
        self.ledger["faults"][-1]["status"] = "blocked"
        self.assertEqual(self.review()["status"], "blocked")
        self.ledger["faults"][-1]["status"] = "eligible_fault_evidence"
        self.runners = [{"id": 3, "name": "runspindle-fleet-orphan"}]
        self.assertEqual(self.review()["status"], "blocked")
        self.runners = [{"id": 4, "name": "runspindle-strix-direct-orphan"}]
        self.assertEqual(self.review()["status"], "blocked")

    def test_undrained_or_occupied_state_blocks(self) -> None:
        self.state.set("drained", False)
        self.assertEqual(self.review()["status"], "blocked")
        self.state.set("drained", True)
        self.state.reserve({"repository": "runspindle-core", "id": 42})
        self.assertEqual(self.review()["status"], "blocked")

    def test_remote_source_revision_drift_blocks(self) -> None:
        self.source["checks"][0]["sha"] = "0" * 40
        self.assertEqual(self.review()["status"], "blocked")

    def test_busy_or_missing_admission_lock_blocks_before_evidence_reads(self) -> None:
        for name in ("manager.lock", "direct-admission.lock"):
            path = self.directory / name
            with self.subTest(name=name), path.open("rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(self.review()["reason"], "Admission lock unavailable")
                fcntl.flock(stream, fcntl.LOCK_UN)
            path.unlink()
            self.assertEqual(self.review()["reason"], "Admission lock unavailable")
            path.touch()


if __name__ == "__main__":
    unittest.main()
