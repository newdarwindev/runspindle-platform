"""Read-only evidence review for a manager restart while one job was running."""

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
from .queue_qualification import OBSERVATION_FIELDS, validate_qualification_plan
from .queue_workload_review import live_jobs, live_log, live_run, review_workload
from .state import _validate_schema

MARKER = "RUNSPINDLE_CANDIDATE_EVENT "


def _marker(path: Path, claim: dict[str, Any]) -> dict[str, Any]:
    """Read a pinned private process log and its sole campaign marker."""
    if (not isinstance(claim, dict) or set(claim) != {"path", "sha256", "size"}
            or claim["path"] != str(path) or path.is_symlink() or not path.is_file()
            or not re.fullmatch(r"[0-9a-f]{64}", str(claim["sha256"]))
            or type(claim["size"]) is not int or claim["size"] <= 0
            or path.stat().st_size != claim["size"] or digest(path) != claim["sha256"]):
        raise ValueError("Pinned process log unavailable or changed")
    markers = []
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if line.startswith(MARKER):
                markers.append(json.loads(line[len(MARKER):]))
    if (digest(path) != claim["sha256"] or path.stat().st_size != claim["size"]
            or len(markers) != 1 or not isinstance(markers[0], dict)):
        raise ValueError("Exact process marker unavailable")
    return markers[0]


def review_restart_work(
    plan: dict[str, Any], campaign: dict[str, Any], receipt: dict[str, Any],
    before_log: dict[str, Any], after_log: dict[str, Any], cfg: dict[str, Any],
    state_dir: str | Path, *,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    read_log: Callable[[str, int], bytes] = live_log,
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = live_registrations,
) -> dict[str, Any]:
    """Require a hard process handoff, one continuous job and clean teardown."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        validate_qualification_plan(plan, cfg)
        campaign_id = campaign["campaign_id"]
        resource_id = receipt["resource_id"]
        repository = cfg["owner"] + "/" + receipt["repository"]
        expected_plan = hashlib.sha256(json.dumps(
            {key: plan[key] for key in OBSERVATION_FIELDS},
            sort_keys=True, separators=(",", ":"),
        ).encode()).hexdigest()
        recovery = campaign.get("recovery")
        if (not re.fullmatch(r"[0-9a-f]{32}", campaign_id)
                or not re.fullmatch(r"[0-9a-f]{32}", resource_id)
                or repository not in plan["repositories"]
                or campaign.get("status") != "passed"
                or campaign.get("reason") != "recovered_existing_work"
                or campaign.get("plan_sha256") != expected_plan
                or campaign.get("ready_for_operator_restore") is not True
                or campaign.get("qualified_and_rollback_unchanged") is not True
                or campaign.get("service_unchanged") is not True
                or campaign.get("drained") is not True
                or campaign.get("rollout_qualification") != "not_claimed"
                or not isinstance(recovery, dict)
                or recovery.get("mode") != "existing_work_only"
                or recovery.get("checkpoint_phase_before") != "active"
                or recovery.get("resource_ids") != [resource_id]
                or type(recovery.get("started_unix")) not in (float, int)
                or type(campaign.get("checkpoint_started_unix")) not in (float, int)
                or not campaign["checkpoint_started_unix"] < recovery["started_unix"]
                or len(campaign.get("receipts", [])) != 1
                or campaign["receipts"][0] != receipt):
            return blocked("Single recovered campaign outcome unavailable")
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
        recovery_at = recovery["started_unix"]
        started = datetime.fromisoformat(workload["started_at"].replace("Z", "+00:00")).timestamp()
        completed = datetime.fromisoformat(workload["completed_at"].replace("Z", "+00:00")).timestamp()
        if not started < recovery_at < completed:
            return blocked("Exact GitHub job did not span recovery")
        state = Path(state_dir) / "fleet.sqlite"
        receipt_path = Path(state_dir) / f"candidate-queue-{campaign_id}.json"
        if (state.is_symlink() or not state.is_file()
                or receipt_path.is_symlink() or not receipt_path.is_file()):
            return blocked("Retained state or receipt unavailable")
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            checkpoint_row = db.execute(
                "SELECT value FROM control WHERE key='candidate_campaign_checkpoint'"
            ).fetchone()
            current = json.loads(checkpoint_row[0]) if checkpoint_row else None
            events = [dict(row) for row in db.execute(
                "SELECT id,at,resource,kind,details FROM events WHERE resource=? OR kind IN ('candidate_recovery_started','candidate_checkpoint_settled') ORDER BY id",
                (resource_id,),
            )]
        settlements = [event for event in events
                       if event["kind"] == "candidate_checkpoint_settled"
                       and json.loads(event["details"]).get("campaign_id") == campaign_id]
        if len(settlements) != 1 or settlements[0]["resource"] is not None:
            return blocked("Unique campaign settlement event unavailable")
        checkpoint = json.loads(settlements[0]["details"]).get("checkpoint")
        if (not isinstance(checkpoint, dict)
                    or checkpoint.get("phase") != "closed"
                    or checkpoint.get("campaign_id") != campaign_id
                    or checkpoint.get("plan_sha256") != expected_plan
                    or checkpoint.get("image_sha256") != plan["image_sha256"]
                    or checkpoint.get("protected_images") != plan["qualified_pair_sha256"]
                    or checkpoint.get("execution_controller") != {
                        "source_sha": plan["execution_source_sha"],
                        "controller_sha256": plan["execution_controller_sha256"],
                    }
                    or checkpoint.get("started_unix") != campaign["checkpoint_started_unix"]
                    or checkpoint.get("recovery_started_unix") != recovery_at
                    or checkpoint.get("receipt_sha256") != digest(receipt_path)):
            return blocked("Closed checkpoint differs from retained campaign")
        if isinstance(current, dict) and current.get("campaign_id") == campaign_id and current != checkpoint:
            return blocked("Current checkpoint differs from settlement event")
        recovery_events = [event for event in events
                           if event["kind"] == "candidate_recovery_started"
                           and json.loads(event["details"]).get("campaign_id") == campaign_id]
        if len(recovery_events) != 1:
            return blocked("Unique durable recovery event unavailable")
        event = recovery_events[0]
        details = json.loads(event["details"])
        if (event["resource"] is not None
                or details != {"campaign_id": campaign_id, "resource_ids": [resource_id],
                               "mode": "existing_work_only", "at": recovery_at}
                or abs(event["at"] - recovery_at) > 2):
            return blocked("Recovery event identity or time mismatch")
        resource_events = [e for e in events if e["resource"] == resource_id]
        running = [e for e in resource_events if e["kind"] == "running"
                   and e["id"] < event["id"]
                   and json.loads(e["details"]).get("claimed_job", {}).get("id") == workload["job_id"]]
        cleaning = [e for e in resource_events if e["kind"] == "cleaning" and e["id"] > event["id"]]
        destroyed = [e for e in resource_events if e["kind"] == "destroyed" and e["id"] > event["id"]]
        if (not running or not cleaning or len(destroyed) != 1
                or not (running[-1]["at"] < event["at"] < cleaning[0]["at"] <= destroyed[0]["at"])
                or settlements[0]["id"] <= destroyed[0]["id"]
                or any(e["kind"] in ("cleaning", "destroyed") and e["id"] < event["id"]
                       for e in resource_events)):
            return blocked("Running job did not cross durable recovery before cleanup")
        claim = json.loads(running[-1]["details"])["claimed_job"]
        if (claim.get("status") != "in_progress"
                or claim.get("source_trusted") is not True
                or claim.get("run_id") != workload["run_id"]
                or claim.get("run_attempt") != workload["run_attempt"]
                or claim.get("runner_id") != workload["runner_id"]):
            return blocked("Pre-restart claim differs from completed job")
        log_root = Path(state_dir).resolve() / "candidate-process-logs"
        if (log_root.is_symlink() or not log_root.is_dir()
                or not isinstance(before_log, dict) or not isinstance(after_log, dict)
                or not isinstance(before_log.get("path"), str)
                or not isinstance(after_log.get("path"), str)):
            return blocked("Private process log directory unavailable")
        before_path = Path(before_log["path"])
        after_path = Path(after_log["path"])
        log_dir = before_path.parent
        if (not re.fullmatch(r"trial-[0-9a-f]{32}", log_dir.name)
                or log_dir.parent != log_root or log_dir.is_symlink()
                or not log_dir.is_dir()
                or before_path != log_dir / "before.log"
                or after_path != log_dir / "after.log"):
            return blocked("Pinned process logs are outside one private trial")
        before = _marker(before_path, before_log)
        after = _marker(after_path, after_log)
        if (before.get("kind") != "start" or after.get("kind") != "resume"
                or before.get("campaign_id") != campaign_id
                or after.get("campaign_id") != campaign_id
                or before.get("plan_sha256") != expected_plan
                or before.get("started_unix") != campaign["checkpoint_started_unix"]
                or after.get("resource_ids") != [resource_id]
                or after.get("started_unix") != recovery_at
                or type(before.get("pid")) is not int or before["pid"] <= 0
                or type(after.get("pid")) is not int or after["pid"] <= 0
                or before["pid"] == after["pid"]):
            return blocked("Distinct original and recovered process logs unavailable")
    except (AttributeError, KeyError, OSError, ValueError, TypeError, sqlite3.Error) as error:
        return blocked(str(error) if isinstance(error, ValueError) else type(error).__name__)
    return {
        "status": "eligible_restart_work_evidence", "qualification": "not_claimed",
        "campaign_id": campaign_id, "resource_id": resource_id,
        "repository": repository, "run_id": workload["run_id"],
        "run_attempt": workload["run_attempt"], "job_id": workload["job_id"],
        "runner_id": workload["runner_id"], "recovery_started_unix": recovery_at,
    }
