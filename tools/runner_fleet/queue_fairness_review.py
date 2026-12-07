"""Review one live three-job candidate fairness trial without qualifying an image."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .model import choose_jobs, config
from .queue_capacity_review import review_capacity_overlap
from .queue_cleanup_review import review_cleanup
from .queue_qualification import validate_qualification_plan
from .queue_workload_review import live_jobs, live_log, live_run, review_workload
from .state import _validate_schema

ROUTING = (
    "repository", "id", "run_id", "run_attempt", "head_sha", "head_repository",
    "head_branch", "event", "workflow_path", "name", "labels", "created_at",
)


def review_fairness(
    plan: dict[str, Any], campaign: dict[str, Any],
    receipts: tuple[dict[str, Any], dict[str, Any], dict[str, Any]],
    selection_event_id: int, cfg: dict[str, Any], state_dir: str | Path,
    *,
    review_capacity: Callable[..., dict[str, Any]] = review_capacity_overlap,
    review_job: Callable[..., dict[str, Any]] = review_workload,
    review_teardown: Callable[..., dict[str, Any]] = review_cleanup,
) -> dict[str, Any]:
    """Require two overlapping slots and a third queued job admitted after release."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        if (len(receipts) != 3 or len(campaign.get("receipts", [])) != 3
                or type(selection_event_id) is not int or selection_event_id <= 0):
            return blocked("Exactly three retained jobs and one decision required")
        ids = [r["resource_id"] for r in receipts]
        if len(set(ids)) != 3 or {r["resource_id"] for r in campaign["receipts"]} != set(ids):
            return blocked("Distinct campaign resources required")
        capacity = review_capacity(plan, campaign, receipts[:2], cfg, state_dir)
        if capacity.get("status") != "eligible_capacity_overlap_evidence":
            return blocked("Two-slot overlap unavailable: " + capacity.get("reason", "blocked"))
        if (capacity.get("campaign_id") != campaign["campaign_id"]
                or capacity.get("image_sha256") != plan["image_sha256"]
                or capacity.get("resource_ids") != ids[:2]
                or set(capacity.get("slots", [])) != {0, 1}):
            return blocked("Capacity evidence identity differs")
        third = receipts[2]
        repository = cfg["owner"] + "/" + third["repository"]
        job = review_job(plan, campaign, third, cfg, state_dir, repository,
                         read_run=live_run, read_jobs=live_jobs, read_log=live_log)
        cleanup = review_teardown(campaign, third, state_dir, cfg["owner"])
        if job.get("status") != "eligible_workload_evidence" or cleanup.get("status") != "eligible_cleanup_evidence":
            return blocked("Third job or independent cleanup unavailable")
        if (job["repository"] != repository or job["campaign_id"] != campaign["campaign_id"]
                or job["image_sha256"] != plan["image_sha256"]
                or cleanup["repository"] != repository or cleanup["campaign_id"] != campaign["campaign_id"]
                or cleanup["resource_id"] != ids[2] or cleanup["runner_id"] != job["runner_id"]):
            return blocked("Third job and cleanup identities differ")
        if len({r["repository"] for r in receipts}) != 3:
            return blocked("Three competing repositories required")
        if capacity.get("job_ids") != [r["actual_claim"]["id"] for r in receipts[:2]]:
            return blocked("Capacity jobs and retained claims differ")
        path = Path(state_dir) / "fleet.sqlite"
        if path.is_symlink() or not path.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            event = db.execute("SELECT * FROM events WHERE id=?", (selection_event_id,)).fetchone()
            if event is None or event["kind"] != "candidate_selection" or event["resource"] is not None:
                return blocked("Candidate policy decision unavailable")
            snapshot = json.loads(event["details"])
            if (snapshot.get("campaign_id") != campaign["campaign_id"]
                    or snapshot.get("image_sha256") != plan["image_sha256"]
                    or snapshot.get("active") != [] or snapshot.get("reservation") != "not_claimed"):
                return blocked("Decision scope or empty capacity differs")
            queue = snapshot["queue"]
            selected = snapshot["selected"]
            if (len(queue) != 3 or len(selected) != 2
                    or len({item["repository"] for item in queue}) != 3
                    or any(set(item) != set(ROUTING) for item in queue + selected)):
                return blocked("Three-job decision snapshot incomplete")
            cursor = snapshot["cursor_before"]
            if type(cursor) is not int or not 0 <= cursor < len(cfg["repositories"]):
                return blocked("Decision cursor invalid")
            expected, next_cursor = choose_jobs(cfg, "strix", queue, [], cursor, False,
                                                 candidate_video_workflow=True)
            if selected != expected or snapshot["cursor_after_policy"] != next_cursor:
                return blocked("Recorded policy choice differs")
            if [item["repository"] for item in selected] != [r["repository"] for r in receipts[:2]]:
                return blocked("Selected repositories differ from actual reservations")
            waiting = [item for item in queue if item not in selected]
            if len(waiting) != 1 or waiting[0]["repository"] != third["repository"]:
                return blocked("Waiting repository not preserved")
            for index, receipt in enumerate(receipts):
                item = selected[index] if index < 2 else waiting[0]
                claim = receipt["actual_claim"]
                expected_claim = {
                    "repository": receipt["repository"], "id": claim["id"],
                    "run_id": claim["run_id"], "run_attempt": claim["run_attempt"],
                    "head_sha": claim["head_sha"], "head_repository": cfg["owner"] + "/" + receipt["repository"],
                    "head_branch": claim["head_branch"], "event": claim["event"],
                    "workflow_path": claim["workflow_path"], "name": claim["name"],
                    "labels": claim["labels"], "created_at": claim["created_at"],
                }
                if (item != expected_claim or receipt["requested_job"] != claim["id"]):
                    return blocked("Queued, requested and claimed jobs differ")
            rows = [db.execute("SELECT * FROM resources WHERE id=?", (identity,)).fetchall() for identity in ids]
            if any(len(found) != 1 for found in rows):
                return blocked("Durable resources unavailable")
            if [found[0]["slot"] for found in rows[:2]] not in ([0, 1], [1, 0]):
                return blocked("First reservations did not occupy two slots")
            events = [db.execute("SELECT * FROM events WHERE resource=? ORDER BY id", (identity,)).fetchall()
                      for identity in ids]
            reservations = [[row for row in group if row["kind"] == "reserved"] for group in events]
            if any(len(group) != 1 for group in reservations):
                return blocked("Reservation history ambiguous")
            for index, group in enumerate(reservations):
                recorded = json.loads(group[0]["details"])["job"]
                item = selected[index] if index < 2 else waiting[0]
                if {key: recorded.get(key) for key in ROUTING} != item:
                    return blocked("Actual reservation differs from policy queue")
            first_ids = [group[0]["id"] for group in reservations[:2]]
            third_id = reservations[2][0]["id"]
            destroyed = [min(row["id"] for row in group if row["kind"] == "destroyed")
                         for group in events[:2]]
            if (not selection_event_id < min(first_ids)
                    or not max(first_ids) < min(destroyed)
                    or not min(destroyed) < third_id):
                return blocked("Waiting job was not admitted after slot release")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error):
        return blocked("Fairness readback failed")
    return {
        "status": "eligible_fairness_evidence", "qualification": "not_claimed",
        "campaign_id": campaign["campaign_id"], "image_sha256": plan["image_sha256"],
        "selection_event_id": selection_event_id, "resource_ids": ids,
        "jobs": [
            {"repository": cfg["owner"] + "/" + receipt["repository"],
             "run_id": receipt["actual_claim"]["run_id"],
             "run_attempt": receipt["actual_claim"]["run_attempt"],
             "job_id": receipt["actual_claim"]["id"]}
            for receipt in receipts
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--resource-id", action="append", required=True)
    parser.add_argument("--selection-event-id", type=int, required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        if len(args.resource_id) != 3 or len(set(args.resource_id)) != 3:
            raise ValueError("Three distinct resource IDs required")
        plan = json.loads(args.plan.read_text())
        validate_qualification_plan(plan, config())
        campaign = json.loads(args.campaign.read_text())
        found = [[r for r in campaign["receipts"] if r.get("resource_id") == identity]
                 for identity in args.resource_id]
        if any(len(rows) != 1 for rows in found):
            raise ValueError("Selected resource receipt unavailable")
        result = review_fairness(plan, campaign, (found[0][0], found[1][0], found[2][0]),
                                 args.selection_event_id, config(), args.state_dir)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed", "reason": "Fairness input unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_fairness_evidence" else 2


if __name__ == "__main__":
    raise SystemExit(main())
