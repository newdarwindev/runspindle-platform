"""Freshness and peer isolation require raw and simultaneous live evidence."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.backend import digest
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_isolation_review import CHECKS, review_isolation
from tools.runner_fleet.state import State


class IsolationReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.plan = qualification_plan()
        self.campaign_id = "a" * 32
        resources = []
        for index, repo in enumerate(("runspindle-core", "runspindle-host")):
            resource = self.state.reserve(
                {"repository": repo, "id": index + 11},
                details={
                    "candidate_campaign": self.campaign_id,
                    "candidate_sha256": self.plan["image_sha256"],
                },
            )
            self.state.update(resource, "running", runner_id=index + 100)
            resources.append(resource)
        at = time.time()
        receipts: list[dict[str, Any]] = []
        for index, resource in enumerate(resources):
            self.state.update(
                resource, "running", isolation={key: True for key in CHECKS}
            )
            peer = resources[1 - index]
            proof = {
                "at": at,
                "resource_id": resource["id"],
                "slot": resource["slot"],
                "peer_resource_id": peer["id"],
                "peer_slot": peer["slot"],
                "host_active": True,
                "host_main_pid": 123,
                "host_peer_ssh_reachable": True,
                "peer_address": f"10.231.{peer['slot']}.2",
                "peer_port": 22,
                "peer_denied": True,
            }
            self.state.update(resource, "running", cross_guest_probe=proof)
            path = self.directory / "resources" / resource["id"] / "isolation.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({key: True for key in CHECKS}))
            receipts.append(
                {
                    "resource_id": resource["id"],
                    "repository": resource["repository"],
                    "actual_claim": {
                        "run_id": index + 1,
                        "run_attempt": 1,
                        "id": index + 11,
                    },
                    "isolation": {key: True for key in CHECKS},
                    "isolation_log": {"path": str(path), "sha256": digest(path)},
                    "cross_guest_probe": proof,
                }
            )
        for resource in resources:
            self.state.update(resource, "cleaning")
            self.state.update(resource, "destroyed", cleanup_verified=True)
        first, second = receipts
        self.receipts = first, second
        self.campaign = {
            "campaign_id": self.campaign_id,
            "status": "passed",
            "receipts": list(self.receipts),
        }

    def review(self) -> dict[str, Any]:
        def capacity(*_: object) -> dict[str, Any]:
            return {
                "status": "eligible_capacity_overlap_evidence",
                "campaign_id": self.campaign_id,
                "image_sha256": self.plan["image_sha256"],
                "resource_ids": [r["resource_id"] for r in self.receipts],
                "slots": [0, 1],
                "job_ids": [11, 12],
            }

        return review_isolation(
            self.plan,
            self.campaign,
            self.receipts,
            config(),
            self.directory,
            review_capacity=capacity,
        )

    def test_raw_freshness_and_live_peer_denial_are_evidence_only(self) -> None:
        result = self.review()
        self.assertEqual(result["status"], "eligible_isolation_evidence")
        self.assertEqual(result["qualification"], "not_claimed")

    def test_changed_raw_probe_blocks(self) -> None:
        path = Path(self.receipts[0]["isolation_log"]["path"])
        path.write_text("{}")
        self.assertEqual(self.review()["status"], "blocked")

    def test_matching_receipt_and_raw_probe_cannot_override_durable_state(self) -> None:
        changed = {key: True for key in CHECKS}
        changed["guest_docker_builder"] = False
        path = Path(self.receipts[0]["isolation_log"]["path"])
        path.write_text(json.dumps(changed))
        self.receipts[0]["isolation"] = changed
        self.receipts[0]["isolation_log"]["sha256"] = digest(path)
        self.assertEqual(self.review()["status"], "blocked")

    def test_peer_proof_outside_guest_interval_blocks(self) -> None:
        proof = self.receipts[0]["cross_guest_probe"] | {"at": 1.0}
        self.receipts[0]["cross_guest_probe"] = proof
        self.state.db.execute(
            "UPDATE resources SET details=json_set(details, '$.cross_guest_probe.at', 1) WHERE id=?",
            (self.receipts[0]["resource_id"],),
        )
        self.state.db.execute(
            "UPDATE events SET details=json_set(details, '$.cross_guest_probe.at', 1) WHERE resource=? AND kind='running' AND details LIKE '%cross_guest_probe%'",
            (self.receipts[0]["resource_id"],),
        )
        self.state.db.commit()
        self.assertEqual(self.review()["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
