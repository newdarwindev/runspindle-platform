from __future__ import annotations

import unittest
from typing import Any

from tools.check_platform_validation_run import (
    REPOSITORY,
    REPOSITORY_ID,
    REQUIRED_JOBS,
    VALIDATION_WORKFLOW_ID,
    InvalidEvidence,
    validate_jobs,
    validate_source,
)

HEAD = "a" * 40


class PlatformValidationFollowupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source: dict[str, Any] = {
            "id": 12,
            "run_attempt": 3,
            "workflow_id": VALIDATION_WORKFLOW_ID,
            "path": ".github/workflows/validation.yml",
            "event": "push",
            "head_branch": "main",
            "head_sha": HEAD,
            "repository": {"id": REPOSITORY_ID},
            "head_repository": {"id": REPOSITORY_ID},
            "status": "completed",
            "conclusion": "success",
        }
        self.jobs = [
            {
                "name": name,
                "head_sha": HEAD,
                "status": "completed",
                "conclusion": "success",
                "run_id": 12,
                "run_attempt": 3,
                "runner_id": 42,
            }
            for name in sorted(REQUIRED_JOBS)
        ]

    def source_ids(self, **changes: Any) -> tuple[int, int]:
        return validate_source(
            {"action": "completed", "workflow_run": self.source | changes},
            HEAD,
            REPOSITORY,
            "workflow_run",
        )

    def test_exact_source_and_completed_jobs_pass(self) -> None:
        run, attempt = self.source_ids()
        validate_jobs(
            {"jobs": self.jobs, "total_count": len(self.jobs)}, HEAD, run, attempt
        )

    def test_source_must_be_successful_same_repo_main_push_at_exact_head(self) -> None:
        for change in (
            {"head_sha": "b" * 40},
            {"head_repository": {"id": 42}},
            {"head_branch": "ci/other"},
            {"workflow_id": 42},
            {"path": ".github/workflows/other.yml"},
            {"event": "pull_request"},
            {"conclusion": "cancelled"},
        ):
            with self.subTest(change=change), self.assertRaises(InvalidEvidence):
                self.source_ids(**change)

    def test_missing_duplicate_stale_or_unassigned_check_fails(self) -> None:
        for jobs in (
            self.jobs[1:],
            [self.jobs[1], *self.jobs[1:]],
            *(
                [self.jobs[0] | change, *self.jobs[1:]]
                for change in (
                    {"run_attempt": 2},
                    {"run_id": 13},
                    {"head_sha": "b" * 40},
                    {"status": "queued"},
                    {"conclusion": "skipped"},
                    {"runner_id": 0},
                )
            ),
        ):
            with self.subTest(first=jobs[0]), self.assertRaises(InvalidEvidence):
                validate_jobs({"jobs": jobs, "total_count": len(jobs)}, HEAD, 12, 3)
