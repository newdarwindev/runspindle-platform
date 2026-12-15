"""Exact workload receipts cannot turn unverified fleet faults green."""

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.test_queue_failure_fix_arm import manifest as failure_fix_manifest
from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_acceptance import plan_id, review_selection


class AcceptanceLedgerTests(unittest.TestCase):
    def selection(self, plan: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema_version": 11,
            "plan_id": plan_id(plan),
            "image_sha256": plan["image_sha256"],
            "workloads": [],
            "faults": [],
        }

    def test_empty_ledger_blocks_all_live_scenarios(self) -> None:
        plan = qualification_plan()
        with tempfile.TemporaryDirectory() as directory:
            report = review_selection(plan, self.selection(plan), config(), directory)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["qualification"], "not_claimed")
        self.assertEqual(len(report["workloads"]), 12)
        self.assertEqual(len(report["faults"]), 10)
        self.assertEqual(report["workload_status"], "blocked")
        self.assertEqual(report["fault_status"], "blocked")

    def test_changed_plan_and_duplicate_resource_are_rejected(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        with tempfile.TemporaryDirectory() as directory:
            changed = plan | {"image_sha256": "0" * 64}
            with self.assertRaisesRegex(ValueError, "exact qualification plan"):
                review_selection(changed, selection, config(), directory)
            resource = {"campaign_id": "a" * 32, "resource_id": "b" * 32}
            selection["workloads"] = [
                resource | {"scenario": "platform-ci-push"},
                resource
                | {"scenario": "repository-validation:newdarwindev/runspindle"},
            ]
            with self.assertRaisesRegex(ValueError, "Duplicate, foreign"):
                review_selection(plan, selection, config(), directory)
            selection["workloads"] = [resource | {"scenario": "platform-ci-push"}]
            selection["faults"] = [resource | {"scenario": "registration-cleanup"}]
            with self.assertRaisesRegex(ValueError, "Duplicate, foreign"):
                review_selection(plan, selection, config(), directory)

    def test_one_eligible_job_is_only_one_workload_cell(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id, resource_id = "a" * 32, "b" * 32
        selection["workloads"] = [
            {
                "scenario": "platform-ci-push",
                "campaign_id": campaign_id,
                "resource_id": resource_id,
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / f"candidate-queue-{campaign_id}.json"
            path.write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [{"resource_id": resource_id}],
                    }
                )
            )
            with (
                patch(
                    "tools.runner_fleet.queue_acceptance.review_workload",
                    return_value={
                        "status": "eligible_workload_evidence",
                        "run_id": 1,
                        "run_attempt": 1,
                        "job_id": 2,
                        "qualification": "not_claimed",
                        "campaign_id": campaign_id,
                        "repository": "newdarwindev/runspindle-platform",
                        "runner_id": 3,
                    },
                ) as review,
                patch(
                    "tools.runner_fleet.queue_acceptance.review_cleanup",
                    return_value={
                        "status": "eligible_cleanup_evidence",
                        "campaign_id": campaign_id,
                        "resource_id": resource_id,
                        "repository": "newdarwindev/runspindle-platform",
                        "runner_id": 3,
                    },
                ),
            ):
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
        self.assertEqual(report["workloads"][0]["status"], "eligible_workload_evidence")

    def test_drain_selection_requires_two_distinct_resources_and_event_ids(
        self,
    ) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        item = {
            "scenario": "drain-resume",
            "campaign_id": "a" * 32,
            "resource_ids": ["b" * 32, "c" * 32],
            "pause_event_id": 2,
            "queue_event_id": 4,
            "resume_event_id": 6,
        }
        selection["faults"] = [item]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ("candidate-queue-" + "a" * 32 + ".json")
            path.write_text(
                json.dumps(
                    {
                        "campaign_id": "a" * 32,
                        "receipts": [
                            {"resource_id": "b" * 32},
                            {"resource_id": "c" * 32},
                        ],
                    }
                )
            )
            jobs = [
                {
                    "repository": "newdarwindev/runspindle-core",
                    "run_id": 1,
                    "run_attempt": 1,
                    "job_id": 10,
                },
                {
                    "repository": "newdarwindev/runspindle-host",
                    "run_id": 2,
                    "run_attempt": 1,
                    "job_id": 20,
                },
            ]
            with patch(
                "tools.runner_fleet.queue_acceptance.review_drain_resume",
                return_value={"status": "eligible_drain_resume_evidence", "jobs": jobs},
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
            self.assertEqual(
                next(
                    row for row in report["faults"] if row["scenario"] == "drain-resume"
                )["status"],
                "eligible_fault_evidence",
            )
            selection["faults"][0]["resource_ids"] = ["b" * 32, "b" * 32]
            with self.assertRaisesRegex(ValueError, "Duplicate, foreign"):
                review_selection(plan, selection, config(), directory)

    def test_failure_fix_selection_loads_both_campaigns_and_rejects_reuse(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        item = {
            "scenario": "deliberate-failure-fix",
            "campaign_id": "b" * 32,
            "resource_id": "d" * 32,
            "failure_campaign_id": "a" * 32,
            "failure_resource_id": "c" * 32,
            "arm_event_id": 1,
            "manifest": failure_fix_manifest(),
        }
        selection["faults"] = [item]
        with tempfile.TemporaryDirectory() as directory:
            for campaign_id, resource_id in (
                ("a" * 32, "c" * 32),
                ("b" * 32, "d" * 32),
            ):
                Path(directory, f"candidate-queue-{campaign_id}.json").write_text(
                    json.dumps(
                        {
                            "campaign_id": campaign_id,
                            "receipts": [{"resource_id": resource_id}],
                        }
                    )
                )
            jobs = [
                {
                    "repository": "newdarwindev/runspindle-core",
                    "run_id": 1,
                    "run_attempt": 1,
                    "job_id": 10,
                },
                {
                    "repository": "newdarwindev/runspindle-core",
                    "run_id": 2,
                    "run_attempt": 1,
                    "job_id": 20,
                },
            ]
            with patch(
                "tools.runner_fleet.queue_acceptance.review_failure_fix",
                return_value={"status": "eligible_failure_fix_evidence", "jobs": jobs},
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
            self.assertEqual(
                next(
                    row
                    for row in report["faults"]
                    if row["scenario"] == "deliberate-failure-fix"
                )["status"],
                "eligible_fault_evidence",
            )
            selection["faults"].append(
                {
                    "scenario": "registration-cleanup",
                    "campaign_id": "a" * 32,
                    "resource_id": "c" * 32,
                }
            )
            with self.assertRaisesRegex(ValueError, "Duplicate, foreign"):
                review_selection(plan, selection, config(), directory)
        self.assertEqual(report["workload_status"], "blocked")
        self.assertEqual(report["status"], "blocked")

    def test_workload_requires_independent_matching_cleanup(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id, resource_id = "a" * 32, "b" * 32
        selection["workloads"] = [
            {
                "scenario": "platform-ci-push",
                "campaign_id": campaign_id,
                "resource_id": resource_id,
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [{"resource_id": resource_id}],
                    }
                )
            )
            workload = {
                "status": "eligible_workload_evidence",
                "repository": "newdarwindev/runspindle-platform",
                "campaign_id": campaign_id,
                "runner_id": 3,
                "run_id": 1,
                "run_attempt": 1,
                "job_id": 2,
            }
            with (
                patch(
                    "tools.runner_fleet.queue_acceptance.review_workload",
                    return_value=workload,
                ),
                patch(
                    "tools.runner_fleet.queue_acceptance.review_cleanup",
                    return_value={
                        "status": "blocked",
                        "reason": "Runner registration still present",
                    },
                ),
            ):
                report = review_selection(plan, selection, config(), directory)
            self.assertEqual(report["workloads"][0]["status"], "blocked")
            self.assertIn(
                "Runner registration still present", report["workloads"][0]["reason"]
            )
            with (
                patch(
                    "tools.runner_fleet.queue_acceptance.review_workload",
                    return_value=workload,
                ),
                patch(
                    "tools.runner_fleet.queue_acceptance.review_cleanup",
                    return_value={
                        "status": "eligible_cleanup_evidence",
                        "repository": workload["repository"],
                        "campaign_id": campaign_id,
                        "resource_id": resource_id,
                        "runner_id": 4,
                    },
                ),
            ):
                report = review_selection(plan, selection, config(), directory)
            self.assertEqual(report["workloads"][0]["status"], "blocked")
            self.assertIn("identities differ", report["workloads"][0]["reason"])

    def test_registration_cleanup_needs_a_distinct_live_job(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id, resource_id = "a" * 32, "b" * 32
        selection["faults"] = [
            {
                "scenario": "registration-cleanup",
                "campaign_id": campaign_id,
                "resource_id": resource_id,
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [{"resource_id": resource_id}],
                    }
                )
            )
            with patch(
                "tools.runner_fleet.queue_acceptance.review_registration_cleanup",
                return_value={
                    "scenario": "registration-cleanup",
                    "status": "eligible_fault_evidence",
                    "repository": "newdarwindev/runspindle-core",
                    "run_id": 1,
                    "run_attempt": 1,
                    "job_id": 2,
                    "qualification": "not_claimed",
                },
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
        rows = {r["scenario"]: r for r in report["faults"]}
        self.assertEqual(
            rows["registration-cleanup"]["status"], "eligible_fault_evidence"
        )
        self.assertEqual(report["fault_status"], "blocked")
        self.assertEqual(report["qualification"], "not_claimed")

    def test_registration_cleanup_rejects_reused_github_job(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id = "a" * 32
        selection["workloads"] = [
            {
                "scenario": "repository-validation:newdarwindev/runspindle-core",
                "campaign_id": campaign_id,
                "resource_id": "b" * 32,
            }
        ]
        selection["faults"] = [
            {
                "scenario": "registration-cleanup",
                "campaign_id": campaign_id,
                "resource_id": "c" * 32,
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [
                            {"resource_id": "b" * 32},
                            {"resource_id": "c" * 32},
                        ],
                    }
                )
            )
            job = {
                "status": "eligible_workload_evidence",
                "repository": "newdarwindev/runspindle-core",
                "run_id": 1,
                "run_attempt": 1,
                "job_id": 2,
            }
            job |= {"campaign_id": campaign_id, "runner_id": 3}
            with (
                patch(
                    "tools.runner_fleet.queue_acceptance.review_workload",
                    return_value=job,
                ),
                patch(
                    "tools.runner_fleet.queue_acceptance.review_cleanup",
                    return_value={
                        "status": "eligible_cleanup_evidence",
                        "repository": job["repository"],
                        "campaign_id": campaign_id,
                        "resource_id": "b" * 32,
                        "runner_id": 3,
                    },
                ),
                patch(
                    "tools.runner_fleet.queue_acceptance.review_registration_cleanup",
                    return_value={
                        **job,
                        "scenario": "registration-cleanup",
                        "status": "eligible_fault_evidence",
                    },
                ),
            ):
                report = review_selection(plan, selection, config(), directory)
        cleanup = next(
            r for r in report["faults"] if r["scenario"] == "registration-cleanup"
        )
        self.assertEqual(cleanup["status"], "blocked")
        self.assertIn("reused", cleanup["reason"])

    def test_cancellation_requires_distinct_independently_reviewed_job(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id, resource_id = "a" * 32, "b" * 32
        selection["faults"] = [
            {
                "scenario": "cancellation",
                "campaign_id": campaign_id,
                "resource_id": resource_id,
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [{"resource_id": resource_id}],
                    }
                )
            )
            result = {
                "status": "eligible_cancellation_evidence",
                "repository": "newdarwindev/runspindle-core",
                "run_id": 11,
                "run_attempt": 1,
                "job_id": 21,
            }
            with patch(
                "tools.runner_fleet.queue_acceptance.review_cancellation",
                return_value=result,
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
            cancellation = next(
                row for row in report["faults"] if row["scenario"] == "cancellation"
            )
            self.assertEqual(cancellation["status"], "eligible_fault_evidence")
            self.assertEqual(report["fault_status"], "blocked")
            selection["workloads"] = [
                {
                    "scenario": "repository-validation:newdarwindev/runspindle-core",
                    "campaign_id": "c" * 32,
                    "resource_id": "d" * 32,
                }
            ]
            (Path(directory) / ("candidate-queue-" + "c" * 32 + ".json")).write_text(
                json.dumps(
                    {
                        "campaign_id": "c" * 32,
                        "receipts": [{"resource_id": "d" * 32}],
                    }
                )
            )
            with (
                patch(
                    "tools.runner_fleet.queue_acceptance.review_workload",
                    return_value={
                        "status": "eligible_workload_evidence",
                        "repository": "newdarwindev/runspindle-core",
                        "campaign_id": "c" * 32,
                        "runner_id": 9,
                        "run_id": 11,
                        "run_attempt": 1,
                        "job_id": 21,
                    },
                ),
                patch(
                    "tools.runner_fleet.queue_acceptance.review_cleanup",
                    return_value={
                        "status": "eligible_cleanup_evidence",
                        "repository": "newdarwindev/runspindle-core",
                        "campaign_id": "c" * 32,
                        "resource_id": "d" * 32,
                        "runner_id": 9,
                    },
                ),
                patch(
                    "tools.runner_fleet.queue_acceptance.review_cancellation",
                    return_value=result,
                ),
            ):
                report = review_selection(plan, selection, config(), directory)
            cancellation = next(
                row for row in report["faults"] if row["scenario"] == "cancellation"
            )
            self.assertEqual(cancellation["status"], "blocked")
            self.assertIn("reused", cancellation["reason"])

    def test_guest_loss_requires_independent_live_review(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id, resource_id = "a" * 32, "b" * 32
        selection["faults"] = [
            {
                "scenario": "guest-loss",
                "campaign_id": campaign_id,
                "resource_id": resource_id,
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [{"resource_id": resource_id}],
                    }
                )
            )
            with patch(
                "tools.runner_fleet.queue_acceptance.review_guest_loss",
                return_value={
                    "status": "eligible_guest_loss_evidence",
                    "repository": "newdarwindev/runspindle-core",
                    "run_id": 11,
                    "run_attempt": 1,
                    "job_id": 21,
                },
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
        guest_loss = next(
            row for row in report["faults"] if row["scenario"] == "guest-loss"
        )
        self.assertEqual(guest_loss["status"], "eligible_fault_evidence")
        self.assertEqual(report["fault_status"], "blocked")

    def test_fairness_requires_three_distinct_resources_and_jobs(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id = "a" * 32
        identities = ["b" * 32, "c" * 32, "d" * 32]
        selection["faults"] = [
            {
                "scenario": "two-slot-capacity-fairness",
                "campaign_id": campaign_id,
                "resource_ids": identities,
                "selection_event_id": 7,
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [
                            {"resource_id": identity} for identity in identities
                        ],
                    }
                )
            )
            jobs = [
                {
                    "repository": "newdarwindev/runspindle-core",
                    "run_id": index + 1,
                    "run_attempt": 1,
                    "job_id": index + 10,
                }
                for index in range(3)
            ]
            with patch(
                "tools.runner_fleet.queue_acceptance.review_fairness",
                return_value={
                    "status": "eligible_fairness_evidence",
                    "jobs": jobs,
                },
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
            fairness = next(
                row
                for row in report["faults"]
                if row["scenario"] == "two-slot-capacity-fairness"
            )
            self.assertEqual(fairness["status"], "eligible_fault_evidence")
            self.assertEqual(report["fault_status"], "blocked")
            jobs[2] = jobs[0]
            with patch(
                "tools.runner_fleet.queue_acceptance.review_fairness",
                return_value={
                    "status": "eligible_fairness_evidence",
                    "jobs": jobs,
                },
            ):
                report = review_selection(plan, selection, config(), directory)
            fairness = next(
                row
                for row in report["faults"]
                if row["scenario"] == "two-slot-capacity-fairness"
            )
            self.assertEqual(fairness["status"], "blocked")
            selection["faults"][0]["resource_ids"][2] = identities[0]
            with self.assertRaisesRegex(ValueError, "Duplicate, foreign"):
                review_selection(plan, selection, config(), directory)
            selection["faults"][0]["resource_ids"][2] = identities[2]
            selection["workloads"] = [
                {
                    "scenario": "platform-ci-push",
                    "campaign_id": campaign_id,
                    "resource_id": identities[1],
                }
            ]
            with self.assertRaisesRegex(ValueError, "Duplicate, foreign"):
                review_selection(plan, selection, config(), directory)

    def test_isolation_requires_two_distinct_live_jobs(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id = "a" * 32
        identities = ["b" * 32, "c" * 32]
        selection["faults"] = [
            {
                "scenario": "guest-freshness-isolation",
                "campaign_id": campaign_id,
                "resource_ids": identities,
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [
                            {"resource_id": identity} for identity in identities
                        ],
                    }
                )
            )
            jobs = [
                {
                    "repository": "newdarwindev/runspindle-core",
                    "run_id": index + 1,
                    "run_attempt": 1,
                    "job_id": index + 10,
                }
                for index in range(2)
            ]
            with patch(
                "tools.runner_fleet.queue_acceptance.review_isolation",
                return_value={
                    "status": "eligible_isolation_evidence",
                    "jobs": jobs,
                },
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
            isolation = next(
                row
                for row in report["faults"]
                if row["scenario"] == "guest-freshness-isolation"
            )
            self.assertEqual(isolation["status"], "eligible_fault_evidence")
            self.assertEqual(report["fault_status"], "blocked")
            jobs[1] = jobs[0]
            with patch(
                "tools.runner_fleet.queue_acceptance.review_isolation",
                return_value={
                    "status": "eligible_isolation_evidence",
                    "jobs": jobs,
                },
            ):
                report = review_selection(plan, selection, config(), directory)
            isolation = next(
                row
                for row in report["faults"]
                if row["scenario"] == "guest-freshness-isolation"
            )
            self.assertEqual(isolation["status"], "blocked")

    def test_architecture_negative_control_has_exact_job_identity(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id, resource_id = "a" * 32, "b" * 32
        selection["faults"] = [
            {
                "scenario": "incompatible-architecture-exclusion",
                "campaign_id": campaign_id,
                "resource_id": resource_id,
                "selection_event_id": 7,
                "negative_repository": "newdarwindev/runspindle-host",
                "negative_run_id": 11,
                "negative_attempt": 1,
                "negative_job_id": 21,
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [{"resource_id": resource_id}],
                    }
                )
            )
            positive = {
                "repository": "newdarwindev/runspindle-core",
                "run_id": 10,
                "run_attempt": 1,
                "job_id": 20,
            }
            negative = {
                "repository": "newdarwindev/runspindle-host",
                "run_id": 11,
                "run_attempt": 1,
                "job_id": 21,
            }
            with patch(
                "tools.runner_fleet.queue_acceptance.review_architecture_exclusion",
                return_value={
                    "status": "eligible_architecture_exclusion_evidence",
                    "positive_job": positive,
                    "negative_job": negative,
                },
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
            architecture = next(
                row
                for row in report["faults"]
                if row["scenario"] == "incompatible-architecture-exclusion"
            )
            self.assertEqual(architecture["status"], "eligible_fault_evidence")
            self.assertEqual(report["fault_status"], "blocked")
            with patch(
                "tools.runner_fleet.queue_acceptance.review_architecture_exclusion",
                return_value={
                    "status": "eligible_architecture_exclusion_evidence",
                    "positive_job": positive,
                    "negative_job": positive,
                },
            ):
                report = review_selection(plan, selection, config(), directory)
            architecture = next(
                row
                for row in report["faults"]
                if row["scenario"] == "incompatible-architecture-exclusion"
            )
            self.assertEqual(architecture["status"], "blocked")

    def test_restart_work_requires_pinned_logs_and_distinct_job(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id, resource_id = "a" * 32, "b" * 32
        log = {"path": "/private/before.log", "sha256": "c" * 64, "size": 10}
        selection["faults"] = [
            {
                "scenario": "manager-restart-during-work",
                "campaign_id": campaign_id,
                "resource_id": resource_id,
                "before_log": log,
                "after_log": log | {"path": "/private/after.log"},
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [{"resource_id": resource_id}],
                    }
                )
            )
            result = {
                "status": "eligible_restart_work_evidence",
                "repository": "newdarwindev/runspindle-core",
                "run_id": 11,
                "run_attempt": 1,
                "job_id": 21,
            }
            with patch(
                "tools.runner_fleet.queue_acceptance.review_restart_work",
                return_value=result,
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
            row = next(
                r
                for r in report["faults"]
                if r["scenario"] == "manager-restart-during-work"
            )
            self.assertEqual(row["status"], "eligible_fault_evidence")
            self.assertEqual(report["fault_status"], "blocked")
            selection["faults"][0].pop("after_log")
            with self.assertRaisesRegex(ValueError, "Invalid fault selection"):
                review_selection(plan, selection, config(), directory)

    def test_restart_cleanup_requires_pinned_logs_and_distinct_job(self) -> None:
        plan = qualification_plan()
        selection = self.selection(plan)
        campaign_id, resource_id = "a" * 32, "b" * 32
        log = {"path": "/private/before.log", "sha256": "c" * 64, "size": 10}
        selection["faults"] = [
            {
                "scenario": "manager-restart-during-cleanup",
                "campaign_id": campaign_id,
                "resource_id": resource_id,
                "before_log": log,
                "after_log": log | {"path": "/private/after.log"},
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / f"candidate-queue-{campaign_id}.json").write_text(
                json.dumps(
                    {
                        "campaign_id": campaign_id,
                        "receipts": [{"resource_id": resource_id}],
                    }
                )
            )
            result = {
                "status": "eligible_restart_cleanup_evidence",
                "repository": "newdarwindev/runspindle-core",
                "run_id": 11,
                "run_attempt": 1,
                "job_id": 21,
            }
            with patch(
                "tools.runner_fleet.queue_acceptance.review_restart_cleanup",
                return_value=result,
            ) as review:
                report = review_selection(plan, selection, config(), directory)
            review.assert_called_once()
            row = next(
                r
                for r in report["faults"]
                if r["scenario"] == "manager-restart-during-cleanup"
            )
            self.assertEqual(row["status"], "eligible_fault_evidence")
            self.assertEqual(report["fault_status"], "blocked")
            selection["faults"][0].pop("after_log")
            with self.assertRaisesRegex(ValueError, "Invalid fault selection"):
                review_selection(plan, selection, config(), directory)


if __name__ == "__main__":
    unittest.main()
