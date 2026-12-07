"""Read-only gate for resuming one interrupted candidate campaign."""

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

from .backend import helper
from .manager import pages, trusted
from .model import config
from .queue_qualification import OBSERVATION_FIELDS, inspect_qualification_plan
from .queue_workload_review import live_jobs, live_run
from .state import _validate_schema


def live_service(unit: str, *, user: bool = False) -> str:
    command = ["systemctl"] + (["--user"] if user else []) + [
        "show", unit, "-p", "ActiveState", "--value",
    ]
    return subprocess.run(command, capture_output=True, check=True, text=True,
                          timeout=15).stdout.strip()


def live_service_details() -> dict[str, str]:
    result = subprocess.run(
        ["systemctl", "show", "runspindle-fleet.service",
         "--property=ActiveState,SubState,UnitFileState"],
        capture_output=True, check=True, text=True, timeout=15,
    )
    return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)


def live_slot(slot: int) -> dict[str, Any]:
    return helper("observe", slot)


def live_registrations(repository: str) -> list[dict[str, Any]]:
    return pages(f"repos/{repository}/actions/runners", "runners")


def inspect_resume(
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
    """Return eligibility for separate recovery review; never run or admit."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed",
                              "runner_admission": "not_started", "reason": reason}
    try:
        with ExitStack() as stack:
            if not _locks_held:
                for name in ("manager.lock", "direct-admission.lock"):
                    path = Path(state_dir) / name
                    if path.is_symlink() or not path.is_file():
                        return blocked("Admission lock unavailable")
                    stream = stack.enter_context(path.open("rb"))
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            inspected = inspect_plan(plan, cfg, state_dir)
            if (inspected.get("status") != "plan_inspected"
                    or inspected.get("qualification") != "blocked_pending_live_acceptance"
                    or inspected.get("image_sha256") != plan["image_sha256"]):
                return blocked("Exact image, executor or rollback inspection unavailable")
            if (service_state("runspindle-fleet.service") != "inactive"
                    or service_state("runspindle-strix-direct.service", user=True) != "inactive"):
                return blocked("Runner controller still active")
            state = Path(state_dir) / "fleet.sqlite"
            if state.is_symlink() or not state.is_file():
                return blocked("Fleet state unavailable")
            with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                _validate_schema(db)
                def control(key: str) -> Any:
                    row = db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
                    return json.loads(row[0]) if row else None
                checkpoint = control("candidate_campaign_checkpoint")
                if (not isinstance(checkpoint, dict)
                        or checkpoint.get("schema_version") != 1
                        or checkpoint.get("phase") != "active"
                        or not isinstance(checkpoint.get("campaign_id"), str)
                        or not re.fullmatch(r"[0-9a-f]{32}", checkpoint["campaign_id"])
                        or control("drained") is not True or control("error") is not None):
                    return blocked("Interrupted campaign identity or drain state unavailable")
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
                        or type(checkpoint.get("started_unix")) not in (float, int)
                        or type(checkpoint.get("admission_deadline_unix")) not in (float, int)
                        or not checkpoint["started_unix"] < checkpoint["admission_deadline_unix"]
                        or checkpoint["admission_deadline_unix"] - checkpoint["started_unix"] >
                        plan["admission_seconds"] + 5):
                    return blocked("Campaign checkpoint differs from exact plan")
                rows = db.execute("SELECT * FROM resources WHERE phase!='destroyed'").fetchall()
                if not 1 <= len(rows) <= 2 or len({row["slot"] for row in rows}) != len(rows):
                    return blocked("Running candidate reservations unavailable")
                active = []
                for row in rows:
                    details = json.loads(row["details"])
                    claim = details.get("claimed_job")
                    if (row["phase"] != "running" or row["slot"] not in (0, 1)
                            or not re.fullmatch(r"[0-9a-f]{32}", row["id"])
                            or cfg["owner"] + "/" + row["repository"] not in plan["repositories"]
                            or details.get("candidate_campaign") != checkpoint["campaign_id"]
                            or details.get("candidate_sha256") != plan["image_sha256"]
                            or type(details.get("runner_id")) is not int or details["runner_id"] <= 0
                            or row["runner_name"] != "runspindle-fleet-" + row["id"]
                            or type(details.get("candidate_job_deadline")) not in (float, int)
                            or not now() < details["candidate_job_deadline"] <=
                            checkpoint["started_unix"] + plan["admission_seconds"] + 900
                            or not isinstance(claim, dict)
                            or claim.get("status") != "in_progress"
                            or claim.get("source_trusted") is not True
                            or claim.get("runner_id") != details["runner_id"]
                            or claim.get("runner_name") != row["runner_name"]
                            or any(type(claim.get(key)) is not int or claim[key] <= 0
                                   for key in ("id", "run_id", "run_attempt"))
                            or not isinstance(claim.get("head_sha"), str)
                            or not re.fullmatch(r"[0-9a-f]{40}", claim["head_sha"])):
                        return blocked("Running reservation or exact claim unresolved")
                    active.append((row, details, claim))
            owned = {row["slot"]: (row, details, claim) for row, details, claim in active}
            for slot in (0, 1):
                guest = observe_slot(slot)
                if slot in owned:
                    row = owned[slot][0]
                    if (guest.get("slot") != slot or guest.get("resource_id") != row["id"]
                            or guest.get("ActiveState") != "active"
                            or int(guest.get("MainPID", 0)) <= 0):
                        return blocked("Claimed guest ownership or process unavailable")
                elif (guest.get("slot") != slot or guest.get("resource_id") is not None
                      or guest.get("ActiveState") != "inactive"
                      or int(guest.get("MainPID", -1)) != 0):
                    return blocked("Unowned guest slot is not idle")
            expected_runners = {(cfg["owner"] + "/" + row["repository"],
                                 details["runner_id"], row["runner_name"])
                                for row, details, _ in active}
            observed_runners = set()
            for repository in plan["repositories"]:
                for runner in registrations(repository):
                    if (type(runner.get("id")) is not int or runner["id"] <= 0
                            or not isinstance(runner.get("name"), str)):
                        return blocked("Runner inventory incomplete")
                    if runner["name"].startswith(("runspindle-fleet-", "runspindle-strix-direct-")):
                        observed_runners.add((repository, runner["id"], runner["name"]))
            if observed_runners != expected_runners:
                return blocked("Owned runner registration inventory differs")
            for row, details, claim in active:
                repository = cfg["owner"] + "/" + row["repository"]
                if repository not in plan["repositories"]:
                    return blocked("Claimed repository outside plan")
                run = read_run(repository, claim["run_id"], claim["run_attempt"])
                matches = [job for job in read_jobs(repository, claim["run_id"], claim["run_attempt"])
                           if job.get("id") == claim["id"]]
                if (run.get("id") != claim["run_id"]
                        or run.get("run_attempt") != claim["run_attempt"]
                        or run.get("status") not in ("in_progress", "completed")
                        or not trusted(run, repository)
                        or run.get("head_sha") != claim["head_sha"]
                        or run.get("head_repository", {}).get("full_name") != repository
                        or run.get("head_branch") != claim.get("head_branch")
                        or run.get("path") != claim.get("workflow_path")
                        or run.get("event") != claim.get("event")
                        or len(matches) != 1
                        or matches[0].get("runner_id") != details["runner_id"]
                        or matches[0].get("runner_name") != row["runner_name"]
                        or matches[0].get("status") not in ("in_progress", "completed")
                        or matches[0].get("name") != claim.get("name")
                        or set(matches[0].get("labels") or []) != set(claim.get("labels") or [])):
                    return blocked("Live claimed run or job changed")
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError,
            sqlite3.Error, subprocess.SubprocessError):
        return blocked("Recovery preflight readback failed")
    return {"status": "eligible_for_recovery_review", "qualification": "not_claimed",
            "runner_admission": "not_started", "campaign_id": checkpoint["campaign_id"],
            "active_resources": [row["id"] for row, _, _ in active],
            "resume_mode": "existing_work_only"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        result = inspect_resume(json.loads(args.plan.read_text()), config(), args.state_dir)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "runner_admission": "not_started", "reason": "Recovery inputs unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_for_recovery_review" else 2


if __name__ == "__main__":
    raise SystemExit(main())
