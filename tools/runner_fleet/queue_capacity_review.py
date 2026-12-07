"""Read-only two-slot overlap evidence; queue fairness remains unverified."""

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


def _interval(events: list[sqlite3.Row]) -> tuple[float, float]:
    running = [index for index, row in enumerate(events) if row["kind"] == "running"]
    cleaning = [index for index, row in enumerate(events) if row["kind"] == "cleaning"]
    if (not running or not cleaning or max(running) >= cleaning[0]
            or not events[running[0]]["at"] < events[cleaning[0]]["at"]):
        raise ValueError("Running and cleanup interval unavailable")
    return events[running[0]]["at"], events[cleaning[0]]["at"]


def review_capacity_overlap(
    plan: dict[str, Any], campaign: dict[str, Any], receipts: tuple[dict[str, Any], dict[str, Any]],
    cfg: dict[str, Any], state_dir: str | Path,
    *,
    review_job: Callable[..., dict[str, Any]] = review_workload,
    review_teardown: Callable[..., dict[str, Any]] = review_cleanup,
) -> dict[str, Any]:
    """Require two live jobs, overlapping guest intervals and independent cleanup."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        if (campaign.get("status") != "passed"
                or campaign.get("evidence_class") != "bounded_candidate_queue_observation"
                or len(receipts) != 2):
            return blocked("Two passing campaign receipts required")
        ids = [receipt["resource_id"] for receipt in receipts]
        if ids[0] == ids[1] or any(
            sum(row.get("resource_id") == identity for row in campaign.get("receipts", [])) != 1
            for identity in ids
        ):
            return blocked("Distinct retained resources required")
        jobs = []
        for receipt in receipts:
            repository = cfg["owner"] + "/" + receipt["repository"]
            job = review_job(plan, campaign, receipt, cfg, state_dir, repository,
                             read_run=live_run, read_jobs=live_jobs, read_log=live_log)
            if job.get("status") != "eligible_workload_evidence":
                return blocked("Attributed job unavailable: " + job.get("reason", "blocked"))
            cleanup = review_teardown(campaign, receipt, state_dir, cfg["owner"])
            if cleanup.get("status") != "eligible_cleanup_evidence":
                return blocked("Independent cleanup unavailable: " + cleanup.get("reason", "blocked"))
            if (job["repository"] != repository or job["campaign_id"] != campaign["campaign_id"]
                    or cleanup["repository"] != repository or cleanup["campaign_id"] != campaign["campaign_id"]
                    or cleanup["resource_id"] != receipt["resource_id"]
                    or cleanup["runner_id"] != job["runner_id"]):
                return blocked("Job and cleanup identities differ")
            jobs.append(job)
        if jobs[0]["runner_id"] == jobs[1]["runner_id"] or (
            jobs[0]["repository"], jobs[0]["run_id"], jobs[0]["run_attempt"], jobs[0]["job_id"]
        ) == (
            jobs[1]["repository"], jobs[1]["run_id"], jobs[1]["run_attempt"], jobs[1]["job_id"]
        ):
            return blocked("One job or runner reused")
        job_times = [
            (datetime.fromisoformat(job["started_at"].replace("Z", "+00:00")),
             datetime.fromisoformat(job["completed_at"].replace("Z", "+00:00")))
            for job in jobs
        ]
        if not max(t[0] for t in job_times) < min(t[1] for t in job_times):
            return blocked("GitHub jobs did not overlap")
        path = Path(state_dir) / "fleet.sqlite"
        if path.is_symlink() or not path.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            rows = [db.execute("SELECT * FROM resources WHERE id=?", (identity,)).fetchall() for identity in ids]
            if any(len(found) != 1 for found in rows):
                return blocked("Resource state unavailable")
            slots = [found[0]["slot"] for found in rows]
            if set(slots) != {0, 1} or any(
                found[0]["phase"] != "destroyed"
                or found[0]["details"] is None
                or json.loads(found[0]["details"]).get("candidate_campaign") != campaign["campaign_id"]
                or json.loads(found[0]["details"]).get("candidate_sha256") != plan["image_sha256"]
                for found in rows
            ):
                return blocked("Different slots and same image campaign required")
            intervals = [
                _interval(db.execute("SELECT at,kind FROM events WHERE resource=? ORDER BY id", (identity,)).fetchall())
                for identity in ids
            ]
        if not max(t[0] for t in intervals) < min(t[1] for t in intervals):
            return blocked("Guest running intervals did not overlap")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error):
        return blocked("Two-slot readback failed")
    return {
        "status": "eligible_capacity_overlap_evidence", "qualification": "not_claimed",
        "campaign_id": campaign["campaign_id"], "image_sha256": plan["image_sha256"],
        "slots": slots, "resource_ids": ids,
        "job_ids": [job["job_id"] for job in jobs],
        "fairness": "not_verified",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--resource-id", action="append", required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        if len(args.resource_id) != 2 or len(set(args.resource_id)) != 2:
            raise ValueError("Two distinct resource IDs required")
        plan = json.loads(args.plan.read_text())
        validate_qualification_plan(plan, config())
        campaign = json.loads(args.campaign.read_text())
        found = [[receipt for receipt in campaign["receipts"]
                  if receipt.get("resource_id") == identity] for identity in args.resource_id]
        if any(len(rows) != 1 for rows in found):
            raise ValueError("Selected resource receipt unavailable")
        result = review_capacity_overlap(plan, campaign, (found[0][0], found[1][0]),
                                         config(), args.state_dir)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "reason": "Capacity input unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_capacity_overlap_evidence" else 2


if __name__ == "__main__":
    raise SystemExit(main())
