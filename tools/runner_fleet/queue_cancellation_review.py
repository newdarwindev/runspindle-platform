"""Read-only review of a cancelled live candidate job and its teardown."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .model import config
from .queue_cleanup_review import live_registrations, live_slot, review_cleanup
from .queue_qualification import validate_qualification_plan
from .queue_workload_review import live_jobs, live_run
from .state import _validate_schema


def review_cancellation(
    plan: dict[str, Any], campaign: dict[str, Any], receipt: dict[str, Any],
    cfg: dict[str, Any], state_dir: str | Path, *,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = live_registrations,
) -> dict[str, Any]:
    """Require exact GitHub cancellation, durable failure and independent cleanup."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        validate_qualification_plan(plan, cfg)
        repository = cfg["owner"] + "/" + receipt["repository"]
        if (repository not in plan["repositories"]
                or campaign.get("status") != "blocked"
                or campaign.get("reason") != "completed"
                or campaign.get("evidence_class") != "bounded_candidate_queue_observation"
                or campaign.get("assignment_scope") != "repository_queue_not_exact_run"
                or campaign.get("rollout_qualification") != "not_claimed"
                or campaign.get("qualified_and_rollback_unchanged") is not True
                or campaign.get("service_unchanged") is not True
                or campaign.get("drained") is not True
                or campaign.get("ready_for_operator_restore") is not True
                or campaign.get("execution_controller") != {
                    "source_sha": plan["execution_source_sha"],
                    "controller_sha256": plan["execution_controller_sha256"],
                }
                or campaign.get("image_preparation") != {
                    key: plan[key] for key in (
                        "image_source_sha", "controller_sha256", "recipe_sha256",
                        "tool_closure_sha256",
                    )
                }
                or len(campaign.get("receipts", [])) != 1
                or campaign["receipts"][0] != receipt
                or receipt.get("candidate_sha256") != plan["image_sha256"]
                or receipt.get("runner_binding_matches") is not True
                or receipt.get("operational_status") != "failed"
                or receipt.get("cleanup_reason") != "job cancelled"
                or receipt.get("phase") != "destroyed"
                or receipt.get("cleanup_verified") is not True):
            return blocked("Cancelled campaign identity or clean outcome unavailable")
        claim = receipt["actual_claim"]
        run_id, attempt, job_id = (claim[key] for key in ("run_id", "run_attempt", "id"))
        if (any(type(value) is not int or value <= 0 for value in (run_id, attempt, job_id))
                or claim.get("status") != "completed"
                or claim.get("conclusion") != "cancelled"
                or claim.get("source_trusted") is not True
                or claim.get("runner_id") != receipt["registered_runner_id"]
                or claim.get("runner_name") != receipt["registered_runner_name"]):
            return blocked("Exact cancelled runner claim unavailable")
        target = plan["workload_revisions"][repository]
        run = read_run(repository, run_id, attempt)
        if (run.get("id") != run_id or run.get("run_attempt") != attempt
                or run.get("head_sha") != target["sha"]
                or run.get("head_branch") != target["ref"]
                or run.get("head_repository", {}).get("full_name") != repository
                or run.get("path") != target["workflow_path"]
                or run.get("event") != "workflow_dispatch"
                or run.get("status") != "completed"
                or claim.get("head_sha") != target["sha"]
                or claim.get("head_branch") != target["ref"]
                or claim.get("workflow_path") != target["workflow_path"]
                or claim.get("event") != "workflow_dispatch"):
            return blocked("Cancelled job source differs from exact planned run")
        matches = [job for job in read_jobs(repository, run_id, attempt)
                   if job.get("id") == job_id]
        if len(matches) != 1:
            return blocked("Cancelled job absent from exact attempt")
        job = matches[0]
        if (job.get("name") != "strix-linux-x64"
                or set(job.get("labels") or []) != set(cfg["lanes"]["strix-linux-x64"]["labels"])
                or job.get("status") != "completed" or job.get("conclusion") != "cancelled"
                or job.get("runner_id") != receipt["registered_runner_id"]
                or job.get("runner_name") != receipt["registered_runner_name"]
                or any(claim.get(key) != job.get(key) for key in
                       ("name", "labels", "status", "conclusion", "created_at",
                        "started_at", "completed_at"))):
            return blocked("GitHub cancellation or assigned runner differs")
        times = [datetime.fromisoformat(job[key].replace("Z", "+00:00"))
                 for key in ("created_at", "started_at", "completed_at")]
        if any(value.tzinfo is None for value in times) or not times[0] <= times[1] < times[2]:
            return blocked("Cancelled job timing unavailable")
        state = Path(state_dir) / "fleet.sqlite"
        if state.is_symlink() or not state.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            rows = db.execute("SELECT * FROM resources WHERE id=?", (receipt["resource_id"],)).fetchall()
            if len(rows) != 1:
                return blocked("Cancelled reservation unavailable")
            details = json.loads(rows[0]["details"])
            durable_claim = details.get("claimed_job", {})
            if (details.get("candidate_campaign") != campaign["campaign_id"]
                    or details.get("candidate_sha256") != plan["image_sha256"]
                    or details.get("operational_status") != "failed"
                    or details.get("cleanup_reason") != "job cancelled"
                    or any(durable_claim.get(key) != claim.get(key) for key in
                           ("id", "run_id", "run_attempt", "head_sha", "conclusion",
                            "runner_id", "runner_name"))):
                return blocked("Durable cancellation record differs")
        cleanup = review_cleanup(
            campaign, receipt, state_dir, cfg["owner"],
            expected_campaign_status="blocked", observe_slot=observe_slot,
            registrations=registrations,
        )
        if (cleanup.get("status") != "eligible_cleanup_evidence"
                or cleanup.get("repository") != repository
                or cleanup.get("resource_id") != receipt["resource_id"]
                or cleanup.get("runner_id") != job["runner_id"]):
            return blocked("Independent cancellation cleanup unavailable")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RuntimeError, sqlite3.Error):
        return blocked("Cancellation readback failed")
    return {
        "status": "eligible_cancellation_evidence", "qualification": "not_claimed",
        "repository": repository, "campaign_id": campaign["campaign_id"],
        "resource_id": receipt["resource_id"], "run_id": run_id,
        "run_attempt": attempt, "job_id": job_id, "runner_id": job["runner_id"],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--resource-id", required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text())
        campaign = json.loads(args.campaign.read_text())
        rows = [row for row in campaign["receipts"] if row.get("resource_id") == args.resource_id]
        result = review_cancellation(plan, campaign, rows[0], config(), args.state_dir) if len(rows) == 1 else {
            "status": "blocked", "qualification": "not_claimed",
            "reason": "Cancelled resource absent or ambiguous",
        }
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "reason": "Cancellation inputs unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_cancellation_evidence" else 2


if __name__ == "__main__":
    raise SystemExit(main())
