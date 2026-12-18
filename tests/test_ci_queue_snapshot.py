from __future__ import annotations

import json
import stat
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tools.runner_fleet.queue_snapshot import (
    MAX_INPUT_BYTES,
    MAX_ROWS,
    SnapshotError,
    atomic_export,
    load_observation,
    snapshot,
)

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)


def job(number: int, **overrides: Any) -> dict[str, Any]:
    return {
        "repository": "example/platform",
        "run_id": 42,
        "attempt": 1,
        "job_id": number,
        "workflow_id": 314,
        "head_sha": "a" * 40,
        "name": "validation / quality",
        "identity_verified": True,
        "github_state": "queued",
        "route": "matched",
        "dependencies": "ready",
        "admission": "eligible",
        "compatible_free_slot_ids": [0, 1, 2],
        **overrides,
    }


def sample(rows: list[dict[str, Any]], **overrides: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "observed_at": "2026-01-10T11:59:45Z",
        "sources_complete": True,
        "slots": [
            {"id": 0, "state": "free"},
            {"id": 1, "state": "free"},
            {"id": 2, "state": "free"},
            {"id": 3, "state": "active"},
        ],
        "jobs": rows,
        **overrides,
    }


class QueueSnapshotTest(unittest.TestCase):
    def test_aggregate_waiting_and_verified_running_are_not_runnable(self) -> None:
        old = [
            job(
                i,
                github_state="completed",
                github_conclusion="success",
                teardown="verified",
            )
            for i in range(1, 5)
        ]
        candidate = job(5, aggregate=True, dependencies="waiting")
        waiting = snapshot(sample([*old, candidate]), now=NOW)
        self.assertEqual(waiting["rows"][4]["state"], "waiting_dependencies")
        running = snapshot(
            sample(
                [
                    *old,
                    candidate
                    | {
                        "github_state": "in_progress",
                        "dependencies": "ready",
                        "execution_verified": True,
                    },
                ]
            ),
            now=NOW,
        )
        self.assertEqual(running["counts"]["passed"], 4)
        self.assertEqual(running["runnable"], 0)
        self.assertEqual(
            running["slots"],
            {"configured": 4, "free": 3, "active": 1, "quarantined": 0},
        )
        self.assertEqual(running["rows"][4]["reason"], "aggregate_running")

    def test_terminal_workload_failure_retains_independent_teardown(self) -> None:
        row = job(
            1,
            github_state="completed",
            github_conclusion="failure",
            workload_failure_verified=True,
            teardown="verified",
        )
        result = snapshot(sample([row]), now=NOW)["rows"][0]
        self.assertEqual(result["state"], "workload_failed")
        self.assertEqual(result["teardown"], "verified")
        failed_unknown = snapshot(
            sample([row | {"workload_failure_verified": False}]), now=NOW
        )["rows"][0]
        self.assertEqual(failed_unknown["reason"], "terminal_cause_unverified")
        successful = snapshot(
            sample([row | {"github_conclusion": "success", "teardown": "pending"}]),
            now=NOW,
        )
        self.assertEqual(successful["rows"][0]["state"], "ended_waiting_teardown")

    def test_unmatched_obsolete_and_held_jobs_are_never_runnable(self) -> None:
        value = snapshot(
            sample(
                [
                    job(1, route="unmatched"),
                    job(2, aggregate=True, dependencies="invalid"),
                    job(3, admission="held"),
                    job(4, github_state="pending"),
                    job(5, github_state="completed", github_conclusion="cancelled"),
                ]
            ),
            now=NOW,
        )
        self.assertEqual(value["runnable"], 0)
        self.assertEqual(
            [row["state"] for row in value["rows"]],
            [
                "unmatched_route",
                "obsolete_tail",
                "explicit_hold",
                "explicit_hold",
                "explicit_hold",
            ],
        )

    def test_capacity_and_inconsistent_slot_evidence_are_separate(self) -> None:
        truth = snapshot(
            sample(
                [
                    job(1, compatible_free_slot_ids=[0]),
                    job(2, compatible_free_slot_ids=[]),
                    job(3, compatible_free_slot_ids=[3]),
                    job(4, compatible_free_slot_ids=None),
                    job(5, identity_verified=False),
                    job(6, github_state="in_progress"),
                ]
            ),
            now=NOW,
        )
        self.assertEqual(truth["runnable"], 1)
        self.assertEqual(truth["rows"][1]["state"], "capacity_wait")
        self.assertTrue(all(row["state"] == "unknown" for row in truth["rows"][2:]))

    def test_partial_future_and_stale_are_not_healthy_idle(self) -> None:
        for overlay, kind in (
            ({"sources_complete": False}, "unknown"),
            ({"observed_at": "2026-01-10T12:00:01Z"}, "unknown"),
            ({"observed_at": "2026-01-10T11:58:59Z"}, "stale"),
            ({"slots": None}, "unknown"),
        ):
            with self.subTest(overlay=overlay):
                result = snapshot(sample([job(1)], **overlay), now=NOW)
                self.assertEqual(result["freshness"]["state"], kind)
                self.assertIsNone(result["runnable"])
                self.assertIsNone(result["slots"]["free"])
                self.assertEqual(result["rows"][0]["state"], "unknown")
                self.assertIsNone(result["rows"][0]["compatible_free_slots"])

    def test_bounds_duplicate_malformed_and_mixed_status_fail_closed(self) -> None:
        for rows in (
            [job(1), job(1)],
            [job(1, job_id=True)],
            [job(1, github_state="queued", github_conclusion="success")],
            [job(1, compatible_free_slot_ids=[0, 0])],
            [job(1, repository="example/repo?token=x")],
            [job(1, name="x\ny")],
            [job(i) for i in range(1, MAX_ROWS + 2)],
        ):
            with self.subTest(size=len(rows)), self.assertRaises(SnapshotError):
                snapshot(sample(rows), now=NOW)

    def test_private_export_and_evidence_allowlist(self) -> None:
        result = snapshot(
            sample(
                [
                    job(
                        1,
                        raw_log="synthetic private note",
                        evidence_url="https://example.invalid/x",
                    )
                ]
            ),
            now=NOW,
        )
        data = json.dumps(result)
        self.assertNotIn("private note", data)
        self.assertNotIn("example.invalid", data)
        self.assertEqual(
            result["rows"][0]["evidence_url"],
            "https://github.com/example/platform/actions/runs/42/job/1",
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text("previous")
            atomic_export(path, data)
            self.assertEqual(path.read_text(), data)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(
                [entry.name for entry in path.parent.iterdir()], [path.name]
            )

    def test_exporter_loader_rejects_duplicate_keys_and_oversized_input(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "observation.json"
            path.write_text('{"foo":1,"foo":2}')
            with self.assertRaisesRegex(SnapshotError, "duplicate"):
                load_observation(path)
            path.write_bytes(b" " * (MAX_INPUT_BYTES + 1))
            with self.assertRaisesRegex(SnapshotError, "bound"):
                load_observation(path)


if __name__ == "__main__":
    unittest.main()
