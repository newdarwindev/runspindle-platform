"""Review live ARM64 negative control against a Strix candidate reservation."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .model import choose_jobs, config, matching_lane
from .queue_cleanup_review import review_cleanup
from .queue_qualification import validate_qualification_plan
from .queue_workload_review import live_jobs, live_log, live_run, review_workload
from .state import _validate_schema


def review_architecture_exclusion(
    plan: dict[str, Any], campaign: dict[str, Any], receipt: dict[str, Any],
    selection_event_id: int, negative_repository: str, negative_run_id: int,
    negative_attempt: int, negative_job_id: int, cfg: dict[str, Any],
    state_dir: str | Path, *,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    read_log: Callable[[str, int], bytes] = live_log,
    review_positive: Callable[..., dict[str, Any]] = review_workload,
    review_teardown: Callable[..., dict[str, Any]] = review_cleanup,
) -> dict[str, Any]:
    """Require a queued Mac lane beside a selected Strix job, never assigned to candidate."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        if (campaign.get("status") != "passed"
                or campaign.get("evidence_class") != "bounded_candidate_queue_observation"
                or len(campaign.get("receipts", [])) != 1
                or campaign["receipts"][0] != receipt
                or any(type(value) is not int or value <= 0 for value in
                       (selection_event_id, negative_run_id, negative_attempt, negative_job_id))
                or negative_repository not in plan["repositories"]
                or negative_repository == cfg["owner"] + "/" + receipt["repository"]):
            return blocked("Distinct exact positive and negative jobs required")
        positive_repository = cfg["owner"] + "/" + receipt["repository"]
        positive = review_positive(
            plan, campaign, receipt, cfg, state_dir, positive_repository,
            read_run=read_run, read_jobs=read_jobs, read_log=read_log,
        )
        cleanup = review_teardown(campaign, receipt, state_dir, cfg["owner"])
        if positive.get("status") != "eligible_workload_evidence" or cleanup.get("status") != "eligible_cleanup_evidence":
            return blocked("Attributed Strix job or independent cleanup unavailable")
        if (positive["repository"] != positive_repository
                or positive["campaign_id"] != campaign["campaign_id"]
                or positive["image_sha256"] != plan["image_sha256"]
                or cleanup["repository"] != positive_repository
                or cleanup["campaign_id"] != campaign["campaign_id"]
                or cleanup["resource_id"] != receipt["resource_id"]
                or cleanup["runner_id"] != positive["runner_id"]
                or receipt["requested_job"] != positive["job_id"]):
            return blocked("Positive job, reservation and teardown identities differ")
        target = plan["workload_revisions"][negative_repository]
        run = read_run(negative_repository, negative_run_id, negative_attempt)
        if (run.get("id") != negative_run_id or run.get("run_attempt") != negative_attempt
                or run.get("head_sha") != target["sha"]
                or run.get("head_branch") != target["ref"]
                or run.get("event") != "workflow_dispatch"
                or run.get("path") != target["workflow_path"]
                or run.get("head_repository", {}).get("full_name") != negative_repository):
            return blocked("Mac negative-control run differs from planned source")
        matches = [job for job in read_jobs(negative_repository, negative_run_id, negative_attempt)
                   if job.get("id") == negative_job_id]
        if len(matches) != 1:
            return blocked("Exact Mac negative-control job unavailable")
        negative = matches[0]
        mac_lane = matching_lane(cfg, "macbook", negative.get("labels"))
        if (mac_lane not in ("macbook-linux-arm64", "macbook-macos-arm64")
                or matching_lane(cfg, "strix", negative.get("labels")) is not None
                or negative.get("name") != mac_lane
                or negative.get("status") not in ("queued", "in_progress", "completed")):
            return blocked("Negative-control job is not an incompatible Mac lane")
        path = Path(state_dir) / "fleet.sqlite"
        if path.is_symlink() or not path.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            event = db.execute("SELECT * FROM events WHERE id=?", (selection_event_id,)).fetchone()
            if event is None or event["kind"] != "candidate_selection" or event["resource"] is not None:
                return blocked("Competing candidate decision unavailable")
            snapshot = json.loads(event["details"])
            if (snapshot.get("campaign_id") != campaign["campaign_id"]
                    or snapshot.get("image_sha256") != plan["image_sha256"]
                    or snapshot.get("active") != []
                    or snapshot.get("reservation") != "not_claimed"):
                return blocked("Decision scope or capacity differs")
            queue, selected = snapshot["queue"], snapshot["selected"]
            if (len(queue) != 2 or len(selected) != 1
                    or {row["repository"] for row in queue} !=
                    {receipt["repository"], negative_repository.split("/", 1)[1]}):
                return blocked("Two-repository negative control unavailable")
            cursor = snapshot["cursor_before"]
            if type(cursor) is not int or not 0 <= cursor < len(cfg["repositories"]):
                return blocked("Decision cursor invalid")
            expected, next_cursor = choose_jobs(cfg, "strix", queue, [], cursor, False,
                                                 candidate_video_workflow=True)
            if selected != expected or snapshot["cursor_after_policy"] != next_cursor:
                return blocked("Recorded Strix policy choice differs")
            positive_entry = selected[0]
            negative_rows = [row for row in queue if row != positive_entry]
            claim = receipt["actual_claim"]
            expected_positive = {
                "repository": receipt["repository"], "id": positive["job_id"],
                "run_id": positive["run_id"], "run_attempt": positive["run_attempt"],
                "head_sha": positive["source_sha"],
                "head_repository": positive_repository,
                "head_branch": claim["head_branch"], "event": claim["event"],
                "workflow_path": claim["workflow_path"], "name": claim["name"],
                "labels": claim["labels"], "created_at": positive["created_at"],
            }
            if len(negative_rows) != 1 or positive_entry != expected_positive:
                return blocked("Selected Strix job differs from live claim")
            negative_entry = negative_rows[0]
            if (negative_entry != {
                    "repository": negative_repository.split("/", 1)[1],
                    "id": negative_job_id, "run_id": negative_run_id,
                    "run_attempt": negative_attempt, "head_sha": target["sha"],
                    "head_repository": negative_repository, "head_branch": target["ref"],
                    "event": "workflow_dispatch", "workflow_path": target["workflow_path"],
                    "name": mac_lane, "labels": negative["labels"],
                    "created_at": negative["created_at"],
            }):
                return blocked("Queued Mac job differs from GitHub readback")
            rows = db.execute("SELECT * FROM resources").fetchall()
            campaign_rows = [row for row in rows
                             if json.loads(row["details"]).get("candidate_campaign") == campaign["campaign_id"]]
            if len(campaign_rows) != 1 or campaign_rows[0]["id"] != receipt["resource_id"]:
                return blocked("Negative job received a candidate reservation")
            positive_events = db.execute("SELECT * FROM events WHERE resource=? ORDER BY id",
                                         (receipt["resource_id"],)).fetchall()
            reserved = [row for row in positive_events if row["kind"] == "reserved"]
            if (len(reserved) != 1 or reserved[0]["id"] <= selection_event_id
                    or {key: json.loads(reserved[0]["details"])["job"].get(key)
                        for key in positive_entry} != positive_entry):
                return blocked("Selected Strix reservation differs")
        candidate_runners = {(row.get("registered_runner_id"), row.get("registered_runner_name"))
                             for row in campaign["receipts"]}
        if (negative.get("runner_id") == positive["runner_id"]
                or any(negative.get("runner_id") == runner_id and runner_id is not None
                       or negative.get("runner_name") == runner_name and runner_name is not None
                       for runner_id, runner_name in candidate_runners)):
            return blocked("Mac job claimed by candidate runner")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error):
        return blocked("Architecture negative-control readback failed")
    return {
        "status": "eligible_architecture_exclusion_evidence", "qualification": "not_claimed",
        "campaign_id": campaign["campaign_id"], "image_sha256": plan["image_sha256"],
        "resource_id": receipt["resource_id"], "selection_event_id": selection_event_id,
        "positive_job": {"repository": positive_repository, "run_id": positive["run_id"],
                         "run_attempt": positive["run_attempt"], "job_id": positive["job_id"]},
        "negative_job": {"repository": negative_repository, "run_id": negative_run_id,
                         "run_attempt": negative_attempt, "job_id": negative_job_id},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--resource-id", required=True)
    parser.add_argument("--selection-event-id", type=int, required=True)
    parser.add_argument("--negative-repository", required=True)
    parser.add_argument("--negative-run-id", type=int, required=True)
    parser.add_argument("--negative-attempt", type=int, required=True)
    parser.add_argument("--negative-job-id", type=int, required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text())
        validate_qualification_plan(plan, config())
        campaign = json.loads(args.campaign.read_text())
        rows = [row for row in campaign["receipts"] if row.get("resource_id") == args.resource_id]
        if len(rows) != 1:
            raise ValueError("Positive resource unavailable")
        result = review_architecture_exclusion(
            plan, campaign, rows[0], args.selection_event_id,
            args.negative_repository, args.negative_run_id, args.negative_attempt,
            args.negative_job_id, config(), args.state_dir,
        )
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "reason": "Architecture input unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_architecture_exclusion_evidence" else 2


if __name__ == "__main__":
    raise SystemExit(main())
