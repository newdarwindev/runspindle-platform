"""Cleanup evidence requires independent state, host and GitHub agreement."""

import tempfile
import unittest
from pathlib import Path

from tools.runner_fleet.candidate import record_cleanup_effect
from tools.runner_fleet.queue_cleanup_review import review_cleanup
from tools.runner_fleet.state import State


class CleanupReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.campaign_id = "a" * 32
        self.image = "b" * 64
        job = {
            "repository": "runspindle-core",
            "id": 42,
            "head_sha": "c" * 40,
            "run_id": 7,
            "event": "workflow_dispatch",
            "head_branch": "main",
        }
        self.resource = self.state.reserve(
            job,
            details={
                "candidate_campaign": self.campaign_id,
                "candidate_sha256": self.image,
            },
        )
        self.state.update(self.resource, "running", runner_id=123)
        self.state.update(self.resource, "cleaning")
        observed = {
            "slot": self.resource["slot"],
            "resource_id": None,
            "ActiveState": "inactive",
            "MainPID": "0",
        }
        record_cleanup_effect(
            self.state,
            self.state.active()[0],
            "candidate_guest_destroyed",
            {
                "slot": self.resource["slot"],
                "runner_id": 123,
                "runner_name": self.resource["runner_name"],
                "observed_guest": observed,
                "slot_empty": True,
            },
        )
        record_cleanup_effect(
            self.state,
            self.state.active()[0],
            "candidate_runner_removed",
            {
                "repository": "runspindle-core",
                "runner_id": 123,
                "runner_name": self.resource["runner_name"],
                "registration_absent": True,
            },
        )
        self.state.update(self.resource, "destroyed", cleanup_verified=True)
        self.receipt = {
            "resource_id": self.resource["id"],
            "repository": "runspindle-core",
            "registered_runner_id": 123,
            "registered_runner_name": self.resource["runner_name"],
            "candidate_sha256": self.image,
            "phase": "destroyed",
            "cleanup_verified": True,
        }
        self.campaign = {
            "campaign_id": self.campaign_id,
            "status": "passed",
            "evidence_class": "bounded_candidate_queue_observation",
            "receipts": [self.receipt],
        }
        self.host = {
            "slot": 0,
            "resource_id": None,
            "ActiveState": "inactive",
            "MainPID": "0",
        }
        self.inventory: list[dict[str, object]] = []

    def review(self) -> dict[str, object]:
        return review_cleanup(
            self.campaign,
            self.receipt,
            self.directory,
            "newdarwindev",
            observe_slot=lambda _: self.host,
            registrations=lambda _: self.inventory,
        )

    def test_independent_readback_is_eligible_only(self) -> None:
        result = self.review()
        self.assertEqual(result["status"], "eligible_cleanup_evidence")
        self.assertEqual(result["qualification"], "not_claimed")

    def test_retained_or_renamed_registration_blocks(self) -> None:
        self.inventory = [{"id": 123, "name": "renamed"}]
        self.assertEqual(self.review()["status"], "blocked")
        self.inventory = [{"id": 456, "name": self.resource["runner_name"]}]
        self.assertEqual(self.review()["status"], "blocked")

    def test_live_guest_or_owner_blocks(self) -> None:
        self.host["resource_id"] = self.resource["id"]
        self.assertEqual(self.review()["status"], "blocked")
        self.host["resource_id"] = None
        self.host["ActiveState"] = "active"
        self.assertEqual(self.review()["status"], "blocked")

    def test_unverified_state_or_missing_event_blocks(self) -> None:
        self.state.db.execute(
            "UPDATE resources SET details='{}' WHERE id=?", (self.resource["id"],)
        )
        self.state.db.commit()
        self.assertEqual(self.review()["status"], "blocked")
        self.state.update(
            self.resource,
            "destroyed",
            candidate_campaign=self.campaign_id,
            candidate_sha256=self.image,
            runner_id=123,
            cleanup_verified=True,
        )
        self.assertEqual(self.review()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
