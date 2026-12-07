"""Pause or resume admissions in one live, bounded candidate campaign.

The normal fleet's durable drained flag stays true. This command only changes
the candidate campaign's separate control row; it never starts a controller.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .candidate import process_start_ticks
from .manager import pages
from .model import config
from .queue_qualification import OBSERVATION_FIELDS, inspect_qualification_plan
from .queue_recovery_preflight import live_service, live_slot
from .queue_workflow_preflight import inspect_remote_workflows
from .state import State, _validate_schema


class ReadOnlyState:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db

    def get(self, key: str) -> Any:
        row = self.db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def active(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute(
            "SELECT * FROM resources WHERE phase!='destroyed'"
        )]


def _plan_digest(plan: dict[str, Any]) -> str:
    observation = {key: plan[key] for key in OBSERVATION_FIELDS}
    return hashlib.sha256(json.dumps(
        observation, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def _identity(state: Any, plan: dict[str, Any], now: float,
              process_ticks: Callable[[int], int]) -> tuple[dict[str, Any], dict[str, Any]]:
    checkpoint = state.get("candidate_campaign_checkpoint")
    control = state.get("candidate_drain_control")
    if (not isinstance(checkpoint, dict) or checkpoint.get("phase") != "active"
            or checkpoint.get("schema_version") != 1
            or not isinstance(checkpoint.get("campaign_id"), str)
            or not re.fullmatch(r"[0-9a-f]{32}", checkpoint["campaign_id"])
            or checkpoint.get("plan_sha256") != _plan_digest(plan)
            or checkpoint.get("image_sha256") != plan["image_sha256"]
            or checkpoint.get("execution_controller") != {
                "source_sha": plan["execution_source_sha"],
                "controller_sha256": plan["execution_controller_sha256"],
            }
            or not isinstance(control, dict)
            or control.get("campaign_id") != checkpoint["campaign_id"]
            or type(control.get("paused")) is not bool
            or type(checkpoint.get("manager_pid")) is not int
            or checkpoint["manager_pid"] <= 0
            or type(checkpoint.get("manager_start_ticks")) is not int
            or checkpoint["manager_start_ticks"] <= 0
            or type(checkpoint.get("admission_deadline_unix")) not in (float, int)
            or now >= checkpoint["admission_deadline_unix"]
            or state.get("drained") is not True
            or state.get("error") is not None):
        raise RuntimeError("Live candidate campaign identity or admission window unavailable")
    try:
        if process_ticks(checkpoint["manager_pid"]) != checkpoint["manager_start_ticks"]:
            raise RuntimeError("Candidate manager process changed")
    except (OSError, ValueError) as error:
        raise RuntimeError("Candidate manager process unavailable") from error
    return checkpoint, control


def change_drain(
    plan: dict[str, Any], state_dir: str | Path, *, pause: bool, execute: bool,
    acknowledge: bool = False,
    inspect_plan: Callable[..., dict[str, Any]] = inspect_qualification_plan,
    inspect_source: Callable[..., dict[str, Any]] = inspect_remote_workflows,
    service_state: Callable[..., str] = live_service,
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = lambda repository: pages(
        f"repos/{repository}/actions/runners", "runners"
    ),
    process_ticks: Callable[[int], int] = process_start_ticks,
    now: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Read-only by default. Resume requires an empty live fleet and fresh pins."""
    cfg = config()
    inspected = inspect_plan(plan, cfg, state_dir)
    if (inspected.get("status") != "plan_inspected"
            or inspected.get("image_sha256") != plan["image_sha256"]):
        raise RuntimeError("Exact candidate image, executor or rollback pair changed")
    source = inspect_source(plan, cfg)
    if source.get("status") != "source_preflight_passed":
        raise RuntimeError("Exact remote qualification workflow preflight blocked")
    if (service_state("runspindle-fleet.service") != "inactive"
            or service_state("runspindle-strix-direct.service", user=True) != "inactive"):
        raise RuntimeError("Standing runner controller active")
    state_path = Path(state_dir) / "fleet.sqlite"
    if state_path.is_symlink() or not state_path.is_file():
        raise RuntimeError("Existing fleet state unavailable")
    with closing(sqlite3.connect(state_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        _validate_schema(db)
        read_state = ReadOnlyState(db)
        checkpoint, control = _identity(read_state, plan, now(), process_ticks)
        if control["paused"] is pause:
            raise RuntimeError("Candidate admission already in requested state")
        if not pause:
            if read_state.active():
                raise RuntimeError("Cannot resume with active candidate resources")
            for slot in (0, 1):
                guest = observe_slot(slot)
                if (guest.get("slot") != slot or guest.get("resource_id") is not None
                        or guest.get("ActiveState") != "inactive"
                        or int(guest.get("MainPID", -1)) != 0):
                    raise RuntimeError("Guest slot not empty before resume")
            for repository in plan["repositories"]:
                runners = registrations(repository)
                if (not isinstance(runners, list)
                        or any(not isinstance(row, dict) or type(row.get("id")) is not int
                               or row["id"] <= 0 or not isinstance(row.get("name"), str)
                               for row in runners)
                        or any(row["name"].startswith(("runspindle-fleet-", "runspindle-strix-direct-"))
                               for row in runners)):
                    raise RuntimeError("Runner inventory not empty before resume")
        result = {
            "status": "eligible_for_candidate_pause" if pause else "eligible_for_candidate_resume",
            "campaign_id": checkpoint["campaign_id"],
            "paused_before": control["paused"],
            "execution": "not_run",
        }
        if not execute:
            return result
        if acknowledge is not True:
            raise ValueError("Separate candidate drain trial acknowledgment required")
        # BEGIN IMMEDIATE serializes the control event with State.reserve's
        # candidate guard. Whichever writer commits first wins the boundary.
        state = State(state_dir)
        try:
            with state.transaction():
                current, current_control = _identity(state, plan, now(), process_ticks)
                if current != checkpoint or current_control != control:
                    raise RuntimeError("Campaign changed during candidate drain review")
                if not pause and state.active():
                    raise RuntimeError("Candidate resource appeared before resume")
                changed = control | {"paused": pause, "changed_unix": now()}
                kind = "candidate_admission_paused" if pause else "candidate_admission_resumed"
                active_ids = sorted(resource["id"] for resource in state.active())
                state._event(None, kind, {
                    "campaign_id": checkpoint["campaign_id"],
                    "plan_sha256": checkpoint["plan_sha256"],
                    "image_sha256": checkpoint["image_sha256"],
                    "active_resources": len(active_ids),
                    "active_resource_ids": active_ids,
                })
                changed["transition_event_id"] = state.db.execute(
                    "SELECT last_insert_rowid()"
                ).fetchone()[0]
                state.db.execute("UPDATE control SET value=? WHERE key='candidate_drain_control'",
                                 (json.dumps(changed),))
        finally:
            state.db.close()
        return result | {"status": "candidate_paused" if pause else "candidate_resumed",
                         "execution": "control_changed"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--state-dir", type=Path,
                        default=Path.home() / ".local/state/runspindle-fleet")
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--pause", action="store_true")
    choice.add_argument("--resume", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--acknowledge-candidate-drain-trial", action="store_true")
    args = parser.parse_args()
    try:
        result = change_drain(
            json.loads(args.plan.read_text()), args.state_dir,
            pause=args.pause, execute=args.execute,
            acknowledge=args.acknowledge_candidate_drain_trial,
        )
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        result = {"status": "blocked", "execution": "not_run", "reason": str(error)}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"].startswith("eligible_") or result["status"].startswith("candidate_") else 2


if __name__ == "__main__":
    raise SystemExit(main())
