"""Synthetic independent readback for one observed candidate workload."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from typing import Any, NamedTuple

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_workload_review import review_workload


class Evidence(NamedTuple):
    plan: dict[str, Any]
    campaign: dict[str, Any]
    receipt: dict[str, Any]
    repository: str
    source: str
    run: dict[str, Any]
    job: dict[str, Any]
    log: Path


class WorkloadReviewTests(unittest.TestCase):
    def evidence(self, directory: str) -> Evidence:
        plan = qualification_plan()
        repository = plan["repositories"][0]
        source = "a" * 40
        resource_id = "f" * 32
        log = Path(directory) / "resources" / resource_id / "github-job.log"
        log.parent.mkdir(parents=True)
        log.write_bytes(b"synthetic implemented validation\n")
        campaign = {
            "evidence_class": "bounded_candidate_queue_observation",
            "status": "passed",
            "assignment_scope": "repository_queue_not_exact_run",
            "qualified_and_rollback_unchanged": True,
            "service_unchanged": True,
            "drained": True,
            "rollout_qualification": "not_claimed",
            "campaign_id": "synthetic-campaign",
            "image_preparation": {
                k: plan[k]
                for k in (
                    "image_source_sha",
                    "controller_sha256",
                    "recipe_sha256",
                    "tool_closure_sha256",
                )
            },
            "execution_controller": {
                "source_sha": plan["execution_source_sha"],
                "controller_sha256": plan["execution_controller_sha256"],
            },
        }
        receipt = {
            "resource_id": resource_id,
            "repository": repository.split("/", 1)[1],
            "candidate_sha256": plan["image_sha256"],
            "phase": "destroyed",
            "cleanup_verified": True,
            "operational_status": "passed",
            "runner_binding_matches": True,
            "registered_runner_id": 123,
            "registered_runner_name": "runspindle-fleet-synthetic",
            "observed_guest": {
                "resource_id": resource_id,
                "ActiveState": "active",
                "MainPID": "1234",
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
            "actual_claim": {
                "run_id": 456,
                "run_attempt": 2,
                "id": 789,
                "head_sha": source,
                "source_trusted": True,
                "workflow_path": ".github/workflows/fleet-qualification.yml",
                "event": "workflow_dispatch",
                "head_branch": "main",
                "runner_id": 123,
                "runner_name": "runspindle-fleet-synthetic",
                "name": "strix-linux-x64",
                "status": "completed",
                "conclusion": "success",
                "created_at": "2026-12-07T11:55:00Z",
                "started_at": "2026-12-07T12:00:00Z",
                "completed_at": "2026-12-07T12:05:00Z",
                "labels": config()["lanes"]["strix-linux-x64"]["labels"],
            },
            "github_job_log": {
                "path": str(log),
                "sha256": hashlib.sha256(log.read_bytes()).hexdigest(),
                "size": log.stat().st_size,
            },
        }
        run = {
            "id": 456,
            "run_attempt": 2,
            "head_sha": source,
            "status": "completed",
            "path": ".github/workflows/fleet-qualification.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_repository": {"full_name": repository},
        }
        job = {
            "id": 789,
            "runner_id": 123,
            "runner_name": "runspindle-fleet-synthetic",
            "name": "strix-linux-x64",
            "labels": config()["lanes"]["strix-linux-x64"]["labels"],
            "status": "completed",
            "conclusion": "success",
            "created_at": "2026-12-07T11:55:00Z",
            "started_at": "2026-12-07T12:00:00Z",
            "completed_at": "2026-12-07T12:05:00Z",
            "steps": [{"name": "Run implemented validation", "conclusion": "success"}],
        }
        return Evidence(plan, campaign, receipt, repository, source, run, job, log)

    def review(self, items: Evidence, directory: str) -> dict[str, Any]:
        plan, campaign, receipt, repo, source, run, job, log = items
        return review_workload(
            plan,
            campaign,
            receipt,
            config(),
            directory,
            repo,
            read_run=lambda *_: run,
            read_jobs=lambda *_: [job],
            read_log=lambda *_: log.read_bytes(),
        )

    def test_exact_readback_is_eligible_evidence_not_qualification(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = self.review(self.evidence(directory), directory)
            self.assertEqual(result["status"], "eligible_workload_evidence")
            self.assertEqual(result["qualification"], "not_claimed")
            self.assertEqual(result["started_at"], "2026-12-07T12:00:00Z")
            self.assertEqual(result["created_at"], "2026-12-07T11:55:00Z")

    def test_job_time_mismatch_or_invalid_interval_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            items = self.evidence(directory)
            items.receipt["actual_claim"]["started_at"] = "2026-12-07T12:01:00Z"
            self.assertEqual(self.review(items, directory)["status"], "blocked")
            items.receipt["actual_claim"]["started_at"] = items.job["started_at"]
            items.receipt["actual_claim"]["created_at"] = "2026-12-07T11:56:00Z"
            self.assertEqual(self.review(items, directory)["status"], "blocked")
            items.receipt["actual_claim"]["created_at"] = items.job["created_at"]
            items.job["completed_at"] = items.job["started_at"]
            items.receipt["actual_claim"]["completed_at"] = items.job["completed_at"]
            self.assertEqual(self.review(items, directory)["status"], "blocked")

    def test_wrong_attempt_runner_or_missing_log_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            original = self.evidence(directory)
            for index, items in (
                (5, original._replace(run={**original.run, "run_attempt": 3})),
                (6, original._replace(job={**original.job, "runner_id": 999})),
            ):
                with self.subTest(index=index):
                    self.assertEqual(self.review(items, directory)["status"], "blocked")
            original.log.unlink()
            self.assertEqual(self.review(original, directory)["status"], "blocked")

    def test_old_receipt_cannot_supply_runner_binding(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            items = self.evidence(directory)
            items = items._replace(
                receipt={
                    k: v
                    for k, v in items.receipt.items()
                    if k != "runner_binding_matches"
                }
            )
            self.assertEqual(self.review(items, directory)["status"], "blocked")

    def test_changed_planned_revision_blocks_green_job(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            items = self.evidence(directory)
            plan = items.plan
            plan["workload_revisions"][items.repository]["sha"] = "b" * 40
            self.assertEqual(self.review(items, directory)["status"], "blocked")

    def test_platform_ci_push_requires_validation_workflow_and_push_event(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plan, campaign, receipt, _, source, run, job, log = self.evidence(directory)
            repository = "newdarwindev/runspindle-platform"
            receipt["repository"] = "runspindle-platform"
            claim = receipt["actual_claim"]
            claim.update(
                workflow_path=".github/workflows/validation.yml",
                event="push",
                head_branch="ci/strix-push-validation",
                name="validation / strix-linux-x64",
            )
            run.update(
                path=claim["workflow_path"],
                event="push",
                head_branch=claim["head_branch"],
                head_repository={"full_name": repository},
            )
            job["name"] = claim["name"]
            result = review_workload(
                plan,
                campaign,
                receipt,
                config(),
                directory,
                repository,
                scenario="platform-ci-push",
                read_run=lambda *_: run,
                read_jobs=lambda *_: [job],
                read_log=lambda *_: log.read_bytes(),
            )
            self.assertEqual(result["status"], "eligible_workload_evidence")
            self.assertEqual(result["scenario"], "platform-ci-push")
            self.assertEqual(
                self.review(
                    Evidence(
                        plan, campaign, receipt, repository, source, run, job, log
                    ),
                    directory,
                )["status"],
                "blocked",
            )


if __name__ == "__main__":
    unittest.main()
