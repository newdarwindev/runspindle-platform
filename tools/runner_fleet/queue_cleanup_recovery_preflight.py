"""Read-only gate for an interrupted candidate cleanup after guest destruction."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import re
import sqlite3
import subprocess
import time
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any, Callable

from .backend import ROOT, helper
from .manager import pages, trusted
from .model import config
from .queue_qualification import OBSERVATION_FIELDS, inspect_qualification_plan
from .queue_recovery_preflight import live_service, live_service_details
from .queue_workload_review import live_jobs, live_run
from .state import _validate_schema


def live_registrations(repository: str) -> list[dict[str, Any]]:
    return pages(f"repos/{repository}/actions/runners", "runners")


def live_slot(slot: int) -> dict[str, Any]:
    return helper("observe", slot)


def inspect_cleanup_resume(
    plan: dict[str, Any], cfg: dict[str, Any], state_dir: str | Path, *,
    inspect_plan: Callable[..., dict[str, Any]] = inspect_qualification_plan,
    service_state: Callable[..., str] = live_service,
    service_details: Callable[[], dict[str, str]] = live_service_details,
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = live_registrations,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    now: Callable[[], float] = time.time,
    _locks_held: bool = False,
) -> dict[str, Any]:
    """Require one exact owned cleanup state; never stop a guest or register work."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed",
                              "runner_admission": "not_started", "reason": reason}
    try:
        state_dir = Path(state_dir)
        with ExitStack() as stack:
            if not _locks_held:
                for name in ("manager.lock", "direct-admission.lock"):
                    path = state_dir / name
                    if path.is_symlink() or not path.is_file():
                        return blocked("Admission lock unavailable")
                    stream = stack.enter_context(path.open("rb"))
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            inspected = inspect_plan(plan, cfg, state_dir)
            if (inspected.get("status") != "plan_inspected"
                    or inspected.get("qualification") != "blocked_pending_live_acceptance"
                    or inspected.get("image_sha256") != plan["image_sha256"]
                    or inspected.get("execution_controller") != {
                        "source_sha": plan["execution_source_sha"],
                        "controller_sha256": plan["execution_controller_sha256"],
                    }):
                return blocked("Exact image, executor or rollback inspection unavailable")
            if (service_state("runspindle-fleet.service") != "inactive"
                    or service_state("runspindle-strix-direct.service", user=True) != "inactive"):
                return blocked("Runner controller still active")
            db_path = state_dir / "fleet.sqlite"
            if db_path.is_symlink() or not db_path.is_file():
                return blocked("Fleet state unavailable")
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                _validate_schema(db)
                def control(key: str) -> Any:
                    row = db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
                    return json.loads(row[0]) if row else None

                checkpoint = control("candidate_campaign_checkpoint")
                if (not isinstance(checkpoint, dict)
                        or checkpoint.get("schema_version") != 1
                        or checkpoint.get("phase") not in ("active", "cleaning")
                        or not isinstance(checkpoint.get("campaign_id"), str)
                        or not re.fullmatch(r"[0-9a-f]{32}", checkpoint["campaign_id"])
                        or control("drained") is not True or control("error") is not None):
                    return blocked("Interrupted cleanup checkpoint or drain state unavailable")
                observation = {key: plan[key] for key in OBSERVATION_FIELDS}
                expected_plan = hashlib.sha256(json.dumps(
                    observation, sort_keys=True, separators=(",", ":")
                ).encode()).hexdigest()
                if (checkpoint.get("plan_sha256") != expected_plan
                        or checkpoint.get("execution_controller") != {
                            "source_sha": plan["execution_source_sha"],
                            "controller_sha256": plan["execution_controller_sha256"],
                        }
                        or checkpoint.get("image_sha256") != plan["image_sha256"]
                        or checkpoint.get("protected_images") != plan["qualified_pair_sha256"]
                        or checkpoint.get("service_before") != service_details()
                        or type(checkpoint.get("started_unix")) not in (float, int)):
                    return blocked("Cleanup checkpoint differs from exact plan")
                rows = db.execute("SELECT * FROM resources WHERE phase!='destroyed'").fetchall()
                if len(rows) != 1:
                    return blocked("Single owned cleaning reservation unavailable")
                row = rows[0]
                details = json.loads(row["details"])
                stage = details.get("candidate_cleanup_stage")
                claim = details.get("claimed_job")
                runner_id = details.get("runner_id")
                repository = cfg["owner"] + "/" + row["repository"]
                if (row["phase"] != "cleaning" or row["slot"] not in (0, 1)
                        or not re.fullmatch(r"[0-9a-f]{32}", row["id"])
                        or repository not in plan["repositories"]
                        or details.get("candidate_campaign") != checkpoint["campaign_id"]
                        or details.get("candidate_sha256") != plan["image_sha256"]
                        or details.get("cleanup_reason") != "job success"
                        or details.get("operational_status") != "passed"
                        or stage not in ("candidate_guest_destroyed", "candidate_runner_removed")
                        or type(runner_id) is not int or runner_id <= 0
                        or row["runner_name"] != "runspindle-fleet-" + row["id"]
                        or not isinstance(claim, dict)
                        or claim.get("status") != "completed"
                        or claim.get("conclusion") != "success"
                        or claim.get("source_trusted") is not True
                        or claim.get("runner_id") != runner_id
                        or claim.get("runner_name") != row["runner_name"]
                        or any(type(claim.get(key)) is not int or claim[key] <= 0
                               for key in ("id", "run_id", "run_attempt"))):
                    return blocked("Owned cleanup stage or exact job claim unavailable")
                effects = details.get("candidate_cleanup_effects")
                if not isinstance(effects, dict):
                    return blocked("Durable cleanup effects unavailable")
                events = [dict(event) for event in db.execute(
                    "SELECT id,at,kind,details FROM events WHERE resource=? AND kind IN ('candidate_guest_destroyed','candidate_runner_removed') ORDER BY id",
                    (row["id"],),
                )]
                expected_kinds = (["candidate_guest_destroyed"] if stage == "candidate_guest_destroyed"
                                  else ["candidate_guest_destroyed", "candidate_runner_removed"])
                if ([event["kind"] for event in events] != expected_kinds
                        or any(json.loads(event["details"]) != effects.get(event["kind"])
                               for event in events)
                        or not checkpoint["started_unix"] <= events[0]["at"] <= now()
                        or now() >= events[0]["at"] + plan["cleanup_seconds"]):
                    return blocked("Cleanup effect order, evidence or deadline unavailable")
                guest_effect = effects["candidate_guest_destroyed"]
                if (guest_effect.get("slot") != row["slot"]
                        or guest_effect.get("runner_id") != runner_id
                        or guest_effect.get("runner_name") != row["runner_name"]
                        or guest_effect.get("slot_empty") is not True
                        or guest_effect.get("observed_guest", {}).get("slot") != row["slot"]
                        or guest_effect.get("observed_guest", {}).get("resource_id") is not None
                        or guest_effect["observed_guest"].get("ActiveState") != "inactive"
                        or int(guest_effect["observed_guest"].get("MainPID", -1)) != 0):
                    return blocked("Recorded guest teardown differs from reservation")
                if stage == "candidate_runner_removed":
                    removed = effects.get("candidate_runner_removed")
                    if (removed != {"repository": row["repository"], "runner_id": runner_id,
                                    "runner_name": row["runner_name"], "registration_absent": True}):
                        return blocked("Recorded runner teardown differs from reservation")
            receipt_path = state_dir / f"candidate-queue-{checkpoint['campaign_id']}.json"
            if receipt_path.exists() or receipt_path.is_symlink():
                return blocked("Campaign receipt already exists")
            for slot in (0, 1):
                guest = observe_slot(slot)
                if (guest.get("slot") != slot or guest.get("resource_id") is not None
                        or guest.get("ActiveState") != "inactive"
                        or int(guest.get("MainPID", -1)) != 0
                        or any((ROOT / "slots" / str(slot)).iterdir())):
                    return blocked("Guest slot or ownership unresolved")
            observed_runners = set()
            for full in plan["repositories"]:
                inventory = registrations(full)
                if not isinstance(inventory, list):
                    return blocked("Runner inventory unavailable")
                for runner in inventory:
                    if (type(runner.get("id")) is not int or runner["id"] <= 0
                            or not isinstance(runner.get("name"), str)):
                        return blocked("Runner inventory incomplete")
                    if runner["name"].startswith(("runspindle-fleet-", "runspindle-strix-direct-")):
                        observed_runners.add((full, runner["id"], runner["name"]))
            expected_runners = ({(repository, runner_id, row["runner_name"])}
                                if stage == "candidate_guest_destroyed" else set())
            if observed_runners != expected_runners:
                return blocked("Owned runner registration inventory differs")
            run = read_run(repository, claim["run_id"], claim["run_attempt"])
            jobs = [job for job in read_jobs(repository, claim["run_id"], claim["run_attempt"])
                    if job.get("id") == claim["id"]]
            target = plan["workload_revisions"][repository]
            if (run.get("id") != claim["run_id"]
                    or run.get("run_attempt") != claim["run_attempt"]
                    or run.get("status") != "completed"
                    or run.get("head_sha") != target["sha"]
                    or claim.get("head_sha") != target["sha"]
                    or run.get("head_branch") != target["ref"]
                    or claim.get("head_branch") != target["ref"]
                    or run.get("head_repository", {}).get("full_name") != repository
                    or run.get("path") != target["workflow_path"]
                    or claim.get("workflow_path") != run.get("path")
                    or claim.get("event") != run.get("event")
                    or not trusted(run, repository)
                    or len(jobs) != 1
                    or jobs[0].get("runner_id") != runner_id
                    or jobs[0].get("runner_name") != row["runner_name"]
                    or jobs[0].get("status") != "completed"
                    or jobs[0].get("conclusion") != "success"):
                return blocked("Exact completed GitHub job changed")
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError,
            sqlite3.Error, subprocess.SubprocessError):
        return blocked("Cleanup recovery preflight readback failed")
    return {"status": "eligible_for_cleanup_recovery_review", "qualification": "not_claimed",
            "runner_admission": "not_started", "campaign_id": checkpoint["campaign_id"],
            "resource_id": row["id"], "stage": stage, "slot": row["slot"],
            "runner_id": runner_id, "runner_name": row["runner_name"],
            "checkpoint_phase_before": checkpoint["phase"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        result = inspect_cleanup_resume(json.loads(args.plan.read_text()), config(), args.state_dir)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "runner_admission": "not_started", "reason": "Cleanup recovery inputs unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_for_cleanup_recovery_review" else 2


if __name__ == "__main__":
    raise SystemExit(main())
