"""Read-only final gate before owner review; never qualifies or promotes an image."""

from __future__ import annotations

import argparse
import fcntl
import json
import sqlite3
import subprocess
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any, Callable

from .backend import helper
from .manager import pages
from .model import config
from .queue_acceptance import plan_id, review_selection, workload_scenarios
from .queue_qualification import FAULT_SCENARIOS, inspect_qualification_plan
from .queue_workflow_preflight import inspect_remote_workflows
from .state import _validate_schema


def live_service(unit: str, *, user: bool = False) -> str:
    command = ["systemctl"] + (["--user"] if user else []) + [
        "show", unit, "-p", "ActiveState", "--value",
    ]
    return subprocess.run(command, check=True, capture_output=True, text=True,
                          timeout=15).stdout.strip()


def live_slot(slot: int) -> dict[str, Any]:
    return helper("observe", slot)


def live_runners(repository: str) -> list[dict[str, Any]]:
    return pages(f"repos/{repository}/actions/runners", "runners")


def _review_final_gate_unlocked(
    plan: dict[str, Any], selection: dict[str, Any], cfg: dict[str, Any],
    state_dir: str | Path, *,
    inspect_plan: Callable[..., dict[str, Any]] = inspect_qualification_plan,
    inspect_source: Callable[..., dict[str, Any]] = inspect_remote_workflows,
    review_ledger: Callable[..., dict[str, Any]] = review_selection,
    service_state: Callable[..., str] = live_service,
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = live_runners,
) -> dict[str, Any]:
    """Report review eligibility only after exact source, matrix and idle readback."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed",
                              "reason": reason}
    try:
        before = inspect_plan(plan, cfg, state_dir)
        if (before.get("status") != "plan_inspected"
                or before.get("image_sha256") != plan["image_sha256"]
                or before.get("qualification") != "blocked_pending_live_acceptance"):
            return blocked("Candidate image or rollback inspection unavailable")
        source_before = inspect_source(plan, cfg)
        if (source_before.get("status") != "source_preflight_passed"
                or not isinstance(source_before.get("checks"), list)
                or [row.get("repository") for row in source_before["checks"]] != plan["repositories"]
                or any(row.get("status") != "source_preflight_passed"
                       or row.get("sha") != plan["workload_revisions"][row["repository"]]["sha"]
                       or row.get("ref") != plan["workload_revisions"][row["repository"]]["ref"]
                       or plan["workload_revisions"][row["repository"]]["workflow_path"] not in
                       row.get("workflow_paths", [])
                       for row in source_before["checks"])):
            return blocked("Exact remote workflow source preflight blocked")
        ledger = review_ledger(plan, selection, cfg, state_dir)
        workload_rows, fault_rows = ledger.get("workloads"), ledger.get("faults")
        if (ledger.get("status") != "blocked"
                or ledger.get("qualification") != "not_claimed"
                or ledger.get("plan_id") != plan_id(plan)
                or ledger.get("image_sha256") != plan["image_sha256"]
                or ledger.get("workload_status") != "eligible"
                or ledger.get("fault_status") != "eligible"
                or not isinstance(workload_rows, list)
                or not isinstance(fault_rows, list)
                or [row.get("scenario") for row in workload_rows] != workload_scenarios(plan)
                or [row.get("scenario") for row in fault_rows] != list(FAULT_SCENARIOS)
                or any(row.get("status") != "eligible_workload_evidence" for row in workload_rows)
                or any(row.get("status") != "eligible_fault_evidence" for row in fault_rows)):
            return blocked("Complete independently reviewed live matrix unavailable")
        state = Path(state_dir) / "fleet.sqlite"
        if state.is_symlink() or not state.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            _validate_schema(db)
            if (db.execute("SELECT count(*) FROM resources WHERE phase!='destroyed'").fetchone()[0]
                    or db.execute("SELECT value FROM control WHERE key='drained'").fetchone() != ("true",)):
                return blocked("Fleet reservations or drain state unresolved")
        if (service_state("runspindle-fleet.service") != "inactive"
                or service_state("runspindle-strix-direct.service", user=True) != "inactive"):
            return blocked("Runner controller still active")
        for slot in (0, 1):
            observed = observe_slot(slot)
            if (observed.get("slot") != slot or observed.get("resource_id") is not None
                    or observed.get("ActiveState") != "inactive"
                    or int(observed.get("MainPID", -1)) != 0):
                return blocked("Guest slot or ownership unresolved")
        for repository in plan["repositories"]:
            runners = registrations(repository)
            if (not isinstance(runners, list)
                    or any(not isinstance(row, dict)
                           or type(row.get("id")) is not int or row["id"] <= 0
                           or not isinstance(row.get("name"), str)
                           for row in runners)
                    or any(row["name"].startswith(("runspindle-fleet-", "runspindle-strix-direct-"))
                           for row in runners)):
                return blocked("Candidate runner registration remains or inventory incomplete")
        after = inspect_plan(plan, cfg, state_dir)
        source_after = inspect_source(plan, cfg)
        if after != before or source_after != source_before:
            return blocked("Image, rollback, executor or remote source changed during review")
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError,
            sqlite3.Error, subprocess.SubprocessError):
        return blocked("Final independent readback failed")
    return {
        "status": "eligible_for_owner_image_review", "qualification": "not_claimed",
        "plan_id": plan_id(plan), "image_sha256": plan["image_sha256"],
        "workload_count": len(workload_rows), "fault_count": len(fault_rows),
        "source_repositories": len(source_before["checks"]),
        "promotion": "not_authorized",
    }


def review_final_gate(
    plan: dict[str, Any], selection: dict[str, Any], cfg: dict[str, Any],
    state_dir: str | Path, *,
    inspect_plan: Callable[..., dict[str, Any]] = inspect_qualification_plan,
    inspect_source: Callable[..., dict[str, Any]] = inspect_remote_workflows,
    review_ledger: Callable[..., dict[str, Any]] = review_selection,
    service_state: Callable[..., str] = live_service,
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = live_runners,
) -> dict[str, Any]:
    """Hold both admission locks for the complete read-only review."""
    try:
        with ExitStack() as stack:
            for name in ("manager.lock", "direct-admission.lock"):
                path = Path(state_dir) / name
                if path.is_symlink() or not path.is_file():
                    raise OSError("Admission lock unavailable")
                stream = stack.enter_context(path.open("rb"))
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return _review_final_gate_unlocked(
                plan, selection, cfg, state_dir,
                inspect_plan=inspect_plan, inspect_source=inspect_source,
                review_ledger=review_ledger, service_state=service_state,
                observe_slot=observe_slot, registrations=registrations,
            )
    except (OSError, BlockingIOError):
        return {"status": "blocked", "qualification": "not_claimed",
                "reason": "Admission lock unavailable"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        result = review_final_gate(json.loads(args.plan.read_text()),
                                   json.loads(args.selection.read_text()),
                                   config(), args.state_dir)
    except (OSError, ValueError, TypeError, KeyError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "reason": "Final review inputs unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_for_owner_image_review" else 2


if __name__ == "__main__":
    raise SystemExit(main())
