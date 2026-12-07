"""Read-only review of a guest lost during an attributed candidate job."""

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


def review_guest_loss(
    plan: dict[str, Any], campaign: dict[str, Any], receipt: dict[str, Any],
    cfg: dict[str, Any], state_dir: str | Path, *,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = live_registrations,
) -> dict[str, Any]:
    """Require a pre-cleanup lost guest, exact claim, and independent teardown."""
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
                or receipt.get("phase") != "destroyed"
                or receipt.get("cleanup_verified") is not True
                or receipt.get("operational_status") != "failed"
                or receipt.get("cleanup_reason") != "forced guest termination during job"
                or receipt.get("remote_cancellation") != "not_requested_guest_cleanup_only"
                or receipt.get("cancellation_identity_verified") is not True):
            return blocked("Guest-loss campaign or clean outcome unavailable")
        claim = receipt["actual_claim"]
        run_id, attempt, job_id = (claim[key] for key in ("run_id", "run_attempt", "id"))
        if (any(type(value) is not int or value <= 0 for value in (run_id, attempt, job_id))
                or claim.get("status") != "in_progress"
                or claim.get("source_trusted") is not True
                or claim.get("runner_id") != receipt["registered_runner_id"]
                or claim.get("runner_name") != receipt["registered_runner_name"]):
            return blocked("Active job claim at guest loss unavailable")
        target = plan["workload_revisions"][repository]
        run = read_run(repository, run_id, attempt)
        if (run.get("id") != run_id or run.get("run_attempt") != attempt
                or run.get("head_sha") != target["sha"]
                or run.get("head_branch") != target["ref"]
                or run.get("head_repository", {}).get("full_name") != repository
                or run.get("path") != target["workflow_path"]
                or run.get("event") != "workflow_dispatch"
                or claim.get("head_sha") != target["sha"]
                or claim.get("head_branch") != target["ref"]
                or claim.get("workflow_path") != target["workflow_path"]
                or claim.get("event") != "workflow_dispatch"):
            return blocked("Lost guest job source differs from planned run")
        matches = [job for job in read_jobs(repository, run_id, attempt)
                   if job.get("id") == job_id]
        if len(matches) != 1:
            return blocked("Lost guest job absent from exact attempt")
        job = matches[0]
        if (job.get("name") != "strix-linux-x64"
                or set(job.get("labels") or []) != set(cfg["lanes"]["strix-linux-x64"]["labels"])
                or job.get("runner_id") != receipt["registered_runner_id"]
                or job.get("runner_name") != receipt["registered_runner_name"]
                or claim.get("name") != job.get("name")
                or set(claim.get("labels") or []) != set(job.get("labels") or [])
                or claim.get("created_at") != job.get("created_at")
                or claim.get("started_at") != job.get("started_at")
                or job.get("status") != "completed"
                or job.get("conclusion") not in ("failure", "cancelled", "timed_out")):
            return blocked("Lost guest job did not reach a distinct failed outcome")
        started = datetime.fromisoformat(job["started_at"].replace("Z", "+00:00"))
        completed = datetime.fromisoformat(job["completed_at"].replace("Z", "+00:00"))
        if started.tzinfo is None or completed.tzinfo is None or not started < completed:
            return blocked("Lost guest job timing unavailable")
        observed = receipt.get("observed_guest")
        state = Path(state_dir) / "fleet.sqlite"
        if state.is_symlink() or not state.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            rows = db.execute("SELECT * FROM resources WHERE id=?", (receipt["resource_id"],)).fetchall()
            if len(rows) != 1:
                return blocked("Guest-loss reservation unavailable")
            row = rows[0]
            details = json.loads(row["details"])
            durable_claim = details.get("claimed_job", {})
            if (not isinstance(observed, dict) or observed.get("slot") != row["slot"]
                    or observed.get("resource_id") not in (None, receipt["resource_id"])
                    or observed.get("ActiveState") not in ("inactive", "failed")
                    or int(observed.get("MainPID", -1)) != 0
                    or details.get("observed_guest") != observed
                    or details.get("candidate_campaign") != campaign["campaign_id"]
                    or details.get("candidate_sha256") != plan["image_sha256"]
                    or details.get("cleanup_reason") != "forced guest termination during job"
                    or details.get("operational_status") != "failed"
                    or details.get("remote_cancellation") != "not_requested_guest_cleanup_only"
                    or details.get("cancellation_identity_verified") is not True
                    or any(durable_claim.get(key) != claim.get(key) for key in
                           ("id", "run_id", "run_attempt", "head_sha", "runner_id", "runner_name"))):
                return blocked("Durable lost-guest observation differs")
            events = [dict(event) for event in db.execute(
                "SELECT kind,details FROM events WHERE resource=? ORDER BY id",
                (receipt["resource_id"],),
            )]
            if not any(event["kind"] == "running"
                       and json.loads(event["details"]).get("cancellation_identity_verified") is True
                       for event in events):
                return blocked("Exact run identity check before loss cleanup unavailable")
        cleanup = review_cleanup(
            campaign, receipt, state_dir, cfg["owner"],
            expected_campaign_status="blocked", observe_slot=observe_slot,
            registrations=registrations,
        )
        if (cleanup.get("status") != "eligible_cleanup_evidence"
                or cleanup.get("repository") != repository
                or cleanup.get("resource_id") != receipt["resource_id"]
                or cleanup.get("runner_id") != job["runner_id"]):
            return blocked("Independent guest-loss cleanup unavailable")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RuntimeError, sqlite3.Error):
        return blocked("Guest-loss readback failed")
    return {
        "status": "eligible_guest_loss_evidence", "qualification": "not_claimed",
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
        result = review_guest_loss(plan, campaign, rows[0], config(), args.state_dir) if len(rows) == 1 else {
            "status": "blocked", "qualification": "not_claimed",
            "reason": "Lost-guest resource absent or ambiguous",
        }
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "reason": "Guest-loss inputs unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_guest_loss_evidence" else 2


if __name__ == "__main__":
    raise SystemExit(main())
