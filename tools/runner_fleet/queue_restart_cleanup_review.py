"""Read-only review of a process restart between guest and runner cleanup."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .backend import digest
from .queue_cleanup_review import live_registrations, live_slot, review_cleanup
from .queue_process_log_review import read_handoff_markers
from .queue_qualification import OBSERVATION_FIELDS, validate_qualification_plan
from .queue_workload_review import live_jobs, live_log, live_run, review_workload
from .state import _validate_schema


def review_restart_cleanup(
    plan: dict[str, Any], campaign: dict[str, Any], receipt: dict[str, Any],
    before_log: dict[str, Any], after_log: dict[str, Any], cfg: dict[str, Any],
    state_dir: str | Path, *,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    read_log: Callable[[str, int], bytes] = live_log,
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = live_registrations,
) -> dict[str, Any]:
    """Require one guest effect before restart and runner effect after it."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        validate_qualification_plan(plan, cfg)
        campaign_id, resource_id = campaign["campaign_id"], receipt["resource_id"]
        repository = cfg["owner"] + "/" + receipt["repository"]
        plan_sha = hashlib.sha256(json.dumps(
            {key: plan[key] for key in OBSERVATION_FIELDS},
            sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        recovery = campaign.get("recovery")
        if (not re.fullmatch(r"[0-9a-f]{32}", campaign_id)
                or not re.fullmatch(r"[0-9a-f]{32}", resource_id)
                or repository not in plan["repositories"]
                or campaign.get("status") != "passed"
                or campaign.get("reason") != "recovered_cleanup"
                or campaign.get("plan_sha256") != plan_sha
                or campaign.get("ready_for_operator_restore") is not True
                or campaign.get("qualified_and_rollback_unchanged") is not True
                or campaign.get("service_unchanged") is not True
                or campaign.get("drained") is not True
                or campaign.get("rollout_qualification") != "not_claimed"
                or not isinstance(recovery, dict)
                or recovery.get("mode") != "cleanup_existing_only"
                or recovery.get("resource_id") != resource_id
                or recovery.get("stage_before") != "candidate_guest_destroyed"
                or recovery.get("checkpoint_phase_before") not in ("active", "cleaning")
                or type(recovery.get("started_unix")) not in (float, int)
                or type(campaign.get("checkpoint_started_unix")) not in (float, int)
                or not campaign["checkpoint_started_unix"] < recovery["started_unix"]
                or len(campaign.get("receipts", [])) != 1
                or campaign["receipts"][0] != receipt):
            return blocked("Single recovered cleanup campaign unavailable")
        workflow_scenario = (
            "platform-ci-push" if repository.endswith("/runspindle-platform")
            and receipt.get("actual_claim", {}).get("event") == "push"
            else f"repository-validation:{repository}"
        )
        workload = review_workload(
            plan, campaign, receipt, cfg, state_dir, repository,
            scenario=workflow_scenario,
            read_run=read_run, read_jobs=read_jobs, read_log=read_log,
        )
        if workload["status"] != "eligible_workload_evidence":
            return blocked("Independent workload unavailable: " + workload.get("reason", "blocked"))
        cleanup = review_cleanup(
            campaign, receipt, state_dir, cfg["owner"],
            observe_slot=observe_slot, registrations=registrations,
        )
        if (cleanup["status"] != "eligible_cleanup_evidence"
                or cleanup["repository"] != workload["repository"]
                or cleanup["runner_id"] != workload["runner_id"]
                or cleanup["campaign_id"] != campaign_id
                or cleanup["resource_id"] != resource_id):
            return blocked("Independent teardown unavailable")
        completed = datetime.fromisoformat(
            workload["completed_at"].replace("Z", "+00:00")
        ).timestamp()
        state = Path(state_dir) / "fleet.sqlite"
        receipt_path = Path(state_dir) / f"candidate-queue-{campaign_id}.json"
        if (state.is_symlink() or not state.is_file()
                or receipt_path.is_symlink() or not receipt_path.is_file()):
            return blocked("Retained state or receipt unavailable")
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            events = [dict(row) for row in db.execute(
                "SELECT id,at,resource,kind,details FROM events WHERE resource=? OR kind IN ('candidate_cleanup_recovery_started','candidate_checkpoint_settled') ORDER BY id",
                (resource_id,),
            )]
        def one(kind: str, *, global_event: bool = False) -> dict[str, Any]:
            rows = [event for event in events if event["kind"] == kind
                    and (not global_event or json.loads(event["details"]).get("campaign_id") == campaign_id)]
            if len(rows) != 1 or rows[0]["resource"] != (None if global_event else resource_id):
                raise ValueError("Unique " + kind + " event unavailable")
            return rows[0]
        guest = one("candidate_guest_destroyed")
        hold = one("candidate_cleanup_hold_started")
        recovery_event = one("candidate_cleanup_recovery_started", global_event=True)
        runner = one("candidate_runner_removed")
        destroyed = one("destroyed")
        settlement = one("candidate_checkpoint_settled", global_event=True)
        recovery_at = recovery["started_unix"]
        hold_details = json.loads(hold["details"])
        if (hold_details.get("campaign_id") != campaign_id
                or hold_details.get("stage") != "candidate_guest_destroyed"
                or type(hold_details.get("seconds")) is not int
                or not 1 <= hold_details["seconds"] <= 90):
            return blocked("Explicit bounded cleanup hold evidence unavailable")
        if (not (campaign["checkpoint_started_unix"] < completed < guest["at"] <=
                 hold["at"] < recovery_event["at"] < runner["at"] <=
                 destroyed["at"] <= settlement["at"])
                or not (guest["id"] < hold["id"] < recovery_event["id"] < runner["id"] <
                        destroyed["id"] < settlement["id"])):
            return blocked("Cleanup effects did not cross one process restart")
        event_details = json.loads(recovery_event["details"])
        if (event_details != {
                "campaign_id": campaign_id, "resource_id": resource_id,
                "stage_before": "candidate_guest_destroyed",
                "mode": "cleanup_existing_only",
                "checkpoint_phase_before": recovery["checkpoint_phase_before"],
                "at": recovery_at,
            } or abs(recovery_event["at"] - recovery_at) > 2):
            return blocked("Cleanup recovery event identity or time mismatch")
        checkpoint = json.loads(settlement["details"]).get("checkpoint")
        if (not isinstance(checkpoint, dict)
                or checkpoint.get("phase") != "closed"
                or checkpoint.get("campaign_id") != campaign_id
                or checkpoint.get("plan_sha256") != plan_sha
                or checkpoint.get("image_sha256") != plan["image_sha256"]
                or checkpoint.get("protected_images") != plan["qualified_pair_sha256"]
                or checkpoint.get("execution_controller") != {
                    "source_sha": plan["execution_source_sha"],
                    "controller_sha256": plan["execution_controller_sha256"],
                }
                or checkpoint.get("started_unix") != campaign["checkpoint_started_unix"]
                or checkpoint.get("recovery_started_unix") != recovery_at
                or checkpoint.get("receipt_sha256") != digest(receipt_path)):
            return blocked("Closed cleanup checkpoint differs from campaign")
        before, after = read_handoff_markers(state_dir, before_log, after_log)
        if (before.get("kind") != "start" or after.get("kind") != "cleanup_resume"
                or before.get("campaign_id") != campaign_id
                or after.get("campaign_id") != campaign_id
                or before.get("plan_sha256") != plan_sha
                or before.get("started_unix") != campaign["checkpoint_started_unix"]
                or after.get("resource_id") != resource_id
                or after.get("stage_before") != "candidate_guest_destroyed"
                or after.get("started_unix") != recovery_at
                or type(before.get("pid")) is not int or before["pid"] <= 0
                or type(after.get("pid")) is not int or after["pid"] <= 0
                or before["pid"] == after["pid"]):
            return blocked("Distinct cleanup process logs unavailable")
    except (AttributeError, KeyError, OSError, ValueError, TypeError, sqlite3.Error) as error:
        return blocked(str(error) if isinstance(error, ValueError) else type(error).__name__)
    return {
        "status": "eligible_restart_cleanup_evidence", "qualification": "not_claimed",
        "campaign_id": campaign_id, "resource_id": resource_id,
        "repository": repository, "run_id": workload["run_id"],
        "run_attempt": workload["run_attempt"], "job_id": workload["job_id"],
        "runner_id": workload["runner_id"], "recovery_started_unix": recovery_at,
    }
