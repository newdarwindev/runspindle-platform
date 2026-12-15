"""Synthetic exact source, arm and campaign ordering for failure/fix review."""

import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.test_queue_failure_fix_arm import manifest as trial_manifest
from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_failure_fix_arm import plan_id
from tools.runner_fleet.queue_failure_fix_review import _failure_job, review_failure_fix
from tools.runner_fleet.queue_qualification import OBSERVATION_FIELDS
from tools.runner_fleet.state import State


def encoded(content: str) -> dict[str, str]:
    return {
        "type": "file",
        "encoding": "base64",
        "content": base64.b64encode(content.encode()).decode(),
    }


class FailureFixReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = State(self.directory)
        self.addCleanup(self.state.db.close)
        self.plan = qualification_plan()
        self.cfg = config()
        self.manifest = trial_manifest()
        self.patch_text = "@@ -1 +1 @@\n-fail\n+pass"
        self.manifest["patch_sha256"] = hashlib.sha256(
            self.patch_text.encode()
        ).hexdigest()
        self.plan_sha = hashlib.sha256(
            json.dumps(
                {key: self.plan[key] for key in OBSERVATION_FIELDS},
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        with self.state.transaction():
            self.state._event(
                None,
                "candidate_failure_fix_armed",
                {
                    "plan_id": plan_id(self.plan),
                    "image_sha256": self.plan["image_sha256"],
                    "manifest": self.manifest,
                },
            )
        self.arm_id = self.state.db.execute("SELECT last_insert_rowid()").fetchone()[0]
        self.campaigns = []
        self.receipts = []
        for index in (0, 1):
            campaign_id = ("a" if index == 0 else "b") * 32
            job = {
                "repository": "runspindle-core",
                "id": index + 41,
                "run_id": index + 31,
                "run_attempt": 1,
            }
            resource = self.state.reserve(job)
            self.state.update(resource, "destroyed")
            receipt = {
                "resource_id": resource["id"],
                "repository": "runspindle-core",
                "candidate_sha256": self.plan["image_sha256"],
                "phase": "destroyed",
                "cleanup_verified": True,
                "runner_binding_matches": True,
                "operational_status": "failed" if index == 0 else "passed",
                "cleanup_reason": "job failure" if index == 0 else "job success",
                "actual_claim": {
                    "run_id": job["run_id"],
                    "run_attempt": 1,
                    "id": job["id"],
                },
            }
            campaign = {
                "campaign_id": campaign_id,
                "status": "blocked" if index == 0 else "passed",
                "reason": "completed",
                "evidence_class": "bounded_candidate_queue_observation",
                "assignment_scope": "repository_queue_not_exact_run",
                "rollout_qualification": "not_claimed",
                "qualified_and_rollback_unchanged": True,
                "service_unchanged": True,
                "drained": True,
                "max_reservations": 1,
                "ready_for_operator_restore": True,
                "plan_sha256": self.plan_sha,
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
                "receipts": [receipt],
            }
            path = self.directory / f"candidate-queue-{campaign_id}.json"
            path.write_text(json.dumps(campaign))
            with self.state.transaction():
                self.state._event(
                    None,
                    "candidate_checkpoint_settled",
                    {
                        "campaign_id": campaign_id,
                        "checkpoint": {
                            "phase": "closed",
                            "plan_sha256": self.plan_sha,
                            "max_reservations": 1,
                            "receipt_sha256": hashlib.sha256(
                                path.read_bytes()
                            ).hexdigest(),
                        },
                    },
                )
            self.campaigns.append(campaign)
            self.receipts.append(receipt)
        self.workflow = """on:\n  workflow_dispatch:\npermissions:\n  contents: read\njobs:\n  strix-linux-x64:\n    name: strix-linux-x64\n    runs-on: [self-hosted, linux, x64, runspindle-isolated, strix]\n    timeout-minutes: 15\n    steps:\n      - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683\n        with:\n          persist-credentials: false\n      - name: Run implemented validation\n        run: echo check\n"""

    def api(self, path: str) -> dict[str, Any]:
        m = self.manifest
        if path.endswith("/git/ref/heads/" + m["ref"]):
            return {"object": {"sha": m["fix_sha"]}}
        if "/compare/" in path:
            return {
                "status": "ahead",
                "ahead_by": 1,
                "behind_by": 0,
                "base_commit": {"sha": m["failure_sha"]},
                "merge_base_commit": {"sha": m["failure_sha"]},
                "commits": [{"sha": m["fix_sha"]}],
                "files": [
                    {
                        "filename": m["changed_file"],
                        "status": "modified",
                        "patch": self.patch_text,
                    }
                ],
            }
        if "/contents/" in path:
            if m["workflow_path"] in path:
                return encoded(self.workflow)
            if m["changed_file"] in path:
                return encoded(m["marker"] + "\n")
        raise AssertionError(path)

    def review(self) -> dict[str, Any]:
        m = self.manifest

        def fixed_job(*_: object, **__: object) -> dict[str, Any]:
            return {
                "status": "eligible_workload_evidence",
                "repository": m["repository"],
                "source_sha": m["fix_sha"],
                "campaign_id": self.campaigns[1]["campaign_id"],
                "runner_id": 102,
                "run_id": 32,
                "run_attempt": 1,
                "job_id": 42,
                "started_at": "2026-12-07T12:00:00Z",
            }

        def teardown(
            campaign: dict[str, Any],
            receipt: dict[str, Any],
            _: object,
            owner: str,
            **__: object,
        ) -> dict[str, Any]:
            return {
                "status": "eligible_cleanup_evidence",
                "resource_id": receipt["resource_id"],
                "repository": owner + "/" + receipt["repository"],
                "runner_id": 101 if campaign == self.campaigns[0] else 102,
            }

        with patch(
            "tools.runner_fleet.queue_failure_fix_review._failure_job",
            return_value={
                "repository": m["repository"],
                "run_id": 31,
                "run_attempt": 1,
                "job_id": 41,
                "runner_id": 101,
                "completed_at": "2026-12-07T11:00:00Z",
            },
        ):
            return review_failure_fix(
                self.plan,
                m,
                self.arm_id,
                self.campaigns[0],
                self.receipts[0],
                self.campaigns[1],
                self.receipts[1],
                self.cfg,
                self.directory,
                read_api=self.api,
                read_jobs=lambda *_: [
                    {
                        "id": 42,
                        "steps": [
                            {
                                "name": m["step_name"],
                                "status": "completed",
                                "conclusion": "success",
                            }
                        ],
                    }
                ],
                read_log=lambda *_: m["marker"].encode(),
                review_fixed=fixed_job,
                review_teardown=teardown,
            )

    def test_exact_arm_source_and_two_campaigns_are_reviewable(self) -> None:
        self.assertEqual(self.review()["status"], "eligible_failure_fix_evidence")

    def test_changed_patch_or_arm_manifest_blocks(self) -> None:
        self.manifest["patch_sha256"] = "0" * 64
        self.assertEqual(self.review()["status"], "blocked")

    def test_failed_job_requires_exact_step_runner_and_remote_log(self) -> None:
        receipt = self.receipts[0]
        job_id, run_id, runner_id = 41, 31, 101
        runner_name = "runspindle-fleet-" + receipt["resource_id"]
        marker = self.manifest["marker"].encode()
        log_path = (
            self.directory / "resources" / receipt["resource_id"] / "github-job.log"
        )
        log_path.parent.mkdir(parents=True)
        log_path.write_bytes(marker)
        receipt.update(
            {
                "registered_runner_id": runner_id,
                "registered_runner_name": runner_name,
                "github_job_log": {
                    "path": str(log_path),
                    "sha256": hashlib.sha256(marker).hexdigest(),
                    "size": len(marker),
                },
                "isolation": {
                    key: True
                    for key in (
                        "host",
                        "lan",
                        "management",
                        "peer",
                        "internet",
                        "dns",
                        "no_host_mounts",
                        "no_management_credentials",
                        "fresh_workdir",
                        "ipv6_disabled",
                    )
                },
                "observed_guest": {
                    "resource_id": receipt["resource_id"],
                    "ActiveState": "active",
                    "MainPID": "123",
                },
            }
        )
        job = {
            "id": job_id,
            "name": "strix-linux-x64",
            "labels": self.cfg["lanes"]["strix-linux-x64"]["labels"],
            "status": "completed",
            "conclusion": "failure",
            "runner_id": runner_id,
            "runner_name": runner_name,
            "created_at": "2026-12-07T10:00:00Z",
            "started_at": "2026-12-07T10:01:00Z",
            "completed_at": "2026-12-07T10:02:00Z",
            "steps": [
                {
                    "name": self.manifest["step_name"],
                    "status": "completed",
                    "conclusion": "failure",
                }
            ],
        }
        receipt["actual_claim"] = {
            key: value for key, value in job.items() if key != "steps"
        } | {
            "run_id": run_id,
            "run_attempt": 1,
            "head_sha": self.manifest["failure_sha"],
            "head_branch": self.manifest["ref"],
            "workflow_path": self.manifest["workflow_path"],
            "event": "workflow_dispatch",
            "source_trusted": True,
        }
        run = {
            "id": run_id,
            "run_attempt": 1,
            "head_sha": self.manifest["failure_sha"],
            "head_branch": self.manifest["ref"],
            "path": self.manifest["workflow_path"],
            "event": "workflow_dispatch",
            "status": "completed",
            "head_repository": {"full_name": self.manifest["repository"]},
        }

        def inspect() -> dict[str, Any]:
            return _failure_job(
                self.plan,
                self.manifest,
                self.campaigns[0],
                receipt,
                self.directory,
                read_run=lambda *_: run,
                read_jobs=lambda *_: [job],
                read_log=lambda *_: marker,
            )

        self.assertEqual(inspect()["job_id"], job_id)
        job["steps"][0]["conclusion"] = "success"
        with self.assertRaisesRegex(ValueError, "Expected failure step"):
            inspect()


if __name__ == "__main__":
    unittest.main()
