"""Independent read-only review of one candidate drain/resume trial."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .model import config
from .queue_cleanup_review import review_cleanup
from .queue_qualification import validate_qualification_plan
from .queue_workload_review import live_jobs, live_log, live_run, review_workload
from .state import _validate_schema


def _seconds(value: str) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Naive GitHub job time")
    return parsed.timestamp()


def review_drain_resume(
    plan: dict[str, Any], campaign: dict[str, Any],
    before: dict[str, Any], after: dict[str, Any],
    pause_event_id: int, queue_event_id: int, resume_event_id: int,
    cfg: dict[str, Any], state_dir: str | Path, *,
    review_job: Callable[..., dict[str, Any]] = review_workload,
    review_teardown: Callable[..., dict[str, Any]] = review_cleanup,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    read_log: Callable[[str, int], bytes] = live_log,
) -> dict[str, Any]:
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        validate_qualification_plan(plan, cfg)
        ids = [before["resource_id"], after["resource_id"]]
        if (campaign.get("status") != "passed"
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
                or len(set(ids)) != 2 or len(campaign.get("receipts", [])) != 2
                or [r.get("resource_id") for r in campaign["receipts"]] != ids
                or any(type(event_id) is not int or event_id <= 0 for event_id in
                       (pause_event_id, queue_event_id, resume_event_id))
                or not pause_event_id < queue_event_id < resume_event_id):
            return blocked("Exact two-job candidate campaign or event order unavailable")
        reviewed = []
        for receipt in (before, after):
            repository = cfg["owner"] + "/" + receipt["repository"]
            if repository not in plan["repositories"]:
                return blocked("Job repository outside exact plan")
            job = review_job(
                plan, campaign, receipt, cfg, state_dir, repository,
                read_run=read_run, read_jobs=read_jobs, read_log=read_log,
            )
            cleanup = review_teardown(campaign, receipt, state_dir, cfg["owner"])
            if (job.get("status") != "eligible_workload_evidence"
                    or cleanup.get("status") != "eligible_cleanup_evidence"
                    or job.get("campaign_id") != campaign["campaign_id"]
                    or job.get("image_sha256") != plan["image_sha256"]
                    or job.get("repository") != repository
                    or cleanup.get("campaign_id") != campaign["campaign_id"]
                    or cleanup.get("resource_id") != receipt["resource_id"]
                    or cleanup.get("runner_id") != job.get("runner_id")
                    or cleanup.get("repository") != repository):
                return blocked("Exact live job or independent cleanup unavailable")
            reviewed.append(job)
        if len({(job["repository"], job["run_id"], job["run_attempt"], job["job_id"])
                for job in reviewed}) != 2:
            return blocked("Drain jobs must be distinct")
        path = Path(state_dir) / "fleet.sqlite"
        if path.is_symlink() or not path.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            events = [dict(row) for row in db.execute(
                "SELECT id,at,resource,kind,details FROM events WHERE id IN (?,?,?) ORDER BY id",
                (pause_event_id, queue_event_id, resume_event_id),
            )]
            if (len(events) != 3
                    or [row["kind"] for row in events] != [
                        "candidate_admission_paused", "candidate_paused_queue_observed",
                        "candidate_admission_resumed",
                    ]
                    or any(row["resource"] is not None for row in events)
                    or not events[0]["at"] < events[1]["at"] < events[2]["at"]):
                return blocked("Durable pause, queue, resume events unavailable")
            paused, queued, resumed = [json.loads(row["details"]) for row in events]
            for control_event in (paused, resumed):
                if (control_event.get("campaign_id") != campaign["campaign_id"]
                        or control_event.get("plan_sha256") != campaign.get("plan_sha256")
                        or control_event.get("image_sha256") != plan["image_sha256"]):
                    return blocked("Drain control event binding differs")
            if (paused.get("active_resources") != 1
                    or paused.get("active_resource_ids") != [ids[0]]
                    or resumed.get("active_resources") != 0
                    or resumed.get("active_resource_ids") != []
                    or queued.get("campaign_id") != campaign["campaign_id"]
                    or queued.get("image_sha256") != plan["image_sha256"]
                    or queued.get("pause_event_id") != pause_event_id
                    or queued.get("active_resource_ids") != []):
                return blocked("Pause ownership or empty resume boundary differs")
            snapshots = queued.get("queue")
            if not isinstance(snapshots, list) or not 1 <= len(snapshots) <= 100:
                return blocked("Fresh paused queue snapshot unavailable")
            claim = after["actual_claim"]
            matching = [row for row in snapshots
                        if isinstance(row, dict) and row.get("repository") == after["repository"]
                        and row.get("id") == claim.get("id")]
            if len(matching) != 1:
                return blocked("Later job absent from paused queue")
            snapshot = matching[0]
            if (snapshot.get("status") != "queued"
                    or snapshot.get("runner_id") is not None
                    or snapshot.get("runner_name") is not None
                    or snapshot.get("head_repository") != reviewed[1]["repository"]
                    or any(snapshot.get(key) != claim.get(claim_key) for key, claim_key in (
                        ("run_id", "run_id"), ("run_attempt", "run_attempt"),
                        ("head_sha", "head_sha"), ("head_branch", "head_branch"),
                        ("event", "event"), ("workflow_path", "workflow_path"),
                        ("name", "name"), ("labels", "labels"),
                        ("created_at", "created_at"),
                    ))):
                return blocked("Paused queued job differs from later exact claim")
            first_events = [dict(row) for row in db.execute(
                "SELECT id,kind,details FROM events WHERE resource=? ORDER BY id", (ids[0],)
            )]
            second_events = [dict(row) for row in db.execute(
                "SELECT id,kind,details FROM events WHERE resource=? ORDER BY id", (ids[1],)
            )]
            if (not first_events or not second_events
                    or first_events[0]["kind"] != "reserved"
                    or second_events[0]["kind"] != "reserved"
                    or first_events[-1]["kind"] != "destroyed"
                    or second_events[-1]["kind"] != "destroyed"
                    or not (first_events[0]["id"] < pause_event_id
                            < first_events[-1]["id"] < queue_event_id
                            < resume_event_id < second_events[0]["id"]
                            < second_events[-1]["id"])):
                return blocked("Reservations and teardown do not bracket drain")
            for event_rows, receipt in ((first_events, before), (second_events, after)):
                reserved = json.loads(event_rows[0]["details"]).get("job", {})
                claim = receipt["actual_claim"]
                if (reserved.get("repository") != receipt["repository"]
                        or reserved.get("id") != claim.get("id")
                        or reserved.get("run_id") != claim.get("run_id")
                        or reserved.get("run_attempt") != claim.get("run_attempt")):
                    return blocked("Reservation differs from exact later job")
            interruption = db.execute(
                "SELECT count(*) FROM events WHERE id>? AND id<? AND kind IN "
                "('reserved','candidate_admission_paused','candidate_admission_resumed')",
                (pause_event_id, resume_event_id),
            ).fetchone()[0]
            if interruption:
                return blocked("Reservation or control transition occurred during pause")
            started_before, completed_before = (_seconds(reviewed[0][key]) for key in
                                                ("started_at", "completed_at"))
            created_after, started_after = (_seconds(reviewed[1][key]) for key in
                                            ("created_at", "started_at"))
            if (not started_before <= events[0]["at"] < completed_before + 1
                    or not created_after <= events[1]["at"] < started_after + 1
                    or not events[2]["at"] < started_after + 1):
                return blocked("GitHub job intervals do not cover the paused queue")
    except (AttributeError, KeyError, OSError, ValueError, RuntimeError, TypeError, sqlite3.Error):
        return blocked("Independent drain/resume readback failed")
    return {
        "status": "eligible_drain_resume_evidence", "qualification": "not_claimed",
        "campaign_id": campaign["campaign_id"], "image_sha256": plan["image_sha256"],
        "resource_ids": ids,
        "event_ids": [pause_event_id, queue_event_id, resume_event_id],
        "jobs": reviewed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path,
                        default=Path.home() / ".local/state/runspindle-fleet")
    parser.add_argument("--before-resource-id", required=True)
    parser.add_argument("--after-resource-id", required=True)
    parser.add_argument("--pause-event-id", type=int, required=True)
    parser.add_argument("--queue-event-id", type=int, required=True)
    parser.add_argument("--resume-event-id", type=int, required=True)
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text())
        campaign = json.loads(args.campaign.read_text())
        receipts = campaign["receipts"]
        before = [r for r in receipts if r.get("resource_id") == args.before_resource_id]
        after = [r for r in receipts if r.get("resource_id") == args.after_resource_id]
        report = review_drain_resume(
            plan, campaign, before[0], after[0], args.pause_event_id,
            args.queue_event_id, args.resume_event_id, config(), args.state_dir,
        ) if len(before) == len(after) == 1 else {
            "status": "blocked", "qualification": "not_claimed",
            "reason": "Selected drain resources unavailable",
        }
    except (AttributeError, KeyError, OSError, ValueError, TypeError):
        report = {"status": "blocked", "qualification": "not_claimed",
                  "reason": "Drain review inputs unavailable"}
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "eligible_drain_resume_evidence" else 2


if __name__ == "__main__":
    raise SystemExit(main())
