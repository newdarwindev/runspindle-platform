"""Record a reviewed failure/fix trial manifest before either candidate job.

Arming records evidence only. It does not push a ref, dispatch a job, start a
controller, or authorize a runner admission.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import re
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path
from typing import Any, Callable

from .model import config
from .queue_qualification import inspect_qualification_plan
from .queue_recovery_preflight import live_service
from .queue_workflow_preflight import inspect_remote_workflows
from .state import State, _validate_schema


FIELDS = frozenset({
    "repository", "ref", "workflow_path", "failure_sha", "fix_sha",
    "marker", "step_name", "changed_file", "patch_sha256",
})


def plan_id(plan: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        plan, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()


def validate_manifest(manifest: dict[str, Any], plan: dict[str, Any]) -> None:
    if not isinstance(manifest, dict) or set(manifest) != FIELDS:
        raise ValueError("Exact failure/fix manifest required")
    repository, ref = manifest["repository"], manifest["ref"]
    if (repository not in plan["repositories"]
            or not isinstance(ref, str)
            or not re.fullmatch(r"ci/[A-Za-z0-9_./-]{1,100}", ref)
            or ".." in ref or "//" in ref or ref.endswith("/")
            or manifest["workflow_path"] != plan["workload_revisions"][repository]["workflow_path"]
            or not isinstance(manifest["changed_file"], str)
            or not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", manifest["changed_file"])
            or manifest["changed_file"].startswith("/")
            or ".." in manifest["changed_file"] or "//" in manifest["changed_file"]
            or not isinstance(manifest["marker"], str)
            or not re.fullmatch(r"RUNSPINDLE_FAULT_[A-Z0-9_]{8,64}", manifest["marker"])
            or not isinstance(manifest["step_name"], str)
            or not 1 <= len(manifest["step_name"]) <= 100
            or any(ord(char) < 32 for char in manifest["step_name"])):
        raise ValueError("Failure/fix source scope or marker invalid")
    for field, width in (("failure_sha", 40), ("fix_sha", 40), ("patch_sha256", 64)):
        if not isinstance(manifest[field], str) or not re.fullmatch(
            r"[0-9a-f]{%d}" % width, manifest[field]
        ):
            raise ValueError("Failure/fix source digest invalid")
    if manifest["failure_sha"] == manifest["fix_sha"]:
        raise ValueError("Failure and fix revisions must differ")


def arm_failure_fix(
    plan: dict[str, Any], manifest: dict[str, Any], state_dir: str | Path, *,
    execute: bool, acknowledge: bool = False,
    inspect_plan: Callable[..., dict[str, Any]] = inspect_qualification_plan,
    inspect_source: Callable[..., dict[str, Any]] = inspect_remote_workflows,
    service_state: Callable[..., str] = live_service,
) -> dict[str, Any]:
    cfg = config()
    validate_manifest(manifest, plan)
    inspected = inspect_plan(plan, cfg, state_dir)
    if (inspected.get("status") != "plan_inspected"
            or inspected.get("image_sha256") != plan["image_sha256"]
            or inspect_source(plan, cfg).get("status") != "source_preflight_passed"):
        raise RuntimeError("Candidate image, executor or remote source preflight blocked")
    if (service_state("runspindle-fleet.service") != "inactive"
            or service_state("runspindle-strix-direct.service", user=True) != "inactive"):
        raise RuntimeError("Standing runner controller active")
    state_path = Path(state_dir) / "fleet.sqlite"
    if state_path.is_symlink() or not state_path.is_file():
        raise RuntimeError("Existing fleet state unavailable")
    with ExitStack() as stack:
        for name in ("manager.lock", "direct-admission.lock"):
            path = Path(state_dir) / name
            if path.is_symlink() or not path.is_file():
                raise RuntimeError("Admission lock unavailable")
            stream = stack.enter_context(path.open("rb"))
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(state_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            _validate_schema(db)
            if (db.execute("SELECT count(*) FROM resources WHERE phase!='destroyed'").fetchone()[0]
                    or db.execute("SELECT value FROM control WHERE key='drained'").fetchone() != ("true",)
                    or db.execute("SELECT value FROM control WHERE key='error'").fetchone() not in (None, ("null",))):
                raise RuntimeError("Fleet resources or drain state unavailable")
            checkpoint = db.execute(
                "SELECT value FROM control WHERE key='candidate_campaign_checkpoint'"
            ).fetchone()
            if checkpoint is not None and json.loads(checkpoint[0]).get("phase") != "closed":
                raise RuntimeError("Prior candidate campaign requires recovery")
        result = {"status": "eligible_to_arm_failure_fix", "execution": "not_run",
                  "plan_id": plan_id(plan), "repository": manifest["repository"],
                  "marker": manifest["marker"]}
        if not execute:
            return result
        if acknowledge is not True:
            raise ValueError("Separate failure/fix trial acknowledgment required")
        state = State(state_dir)
        try:
            with state.transaction():
                if state.active() or state.get("drained") is not True or state.get("error") is not None:
                    raise RuntimeError("Fleet changed before failure/fix arm")
                for row in state.db.execute(
                    "SELECT details FROM events WHERE kind='candidate_failure_fix_armed'"
                ):
                    if json.loads(row[0]).get("manifest", {}).get("marker") == manifest["marker"]:
                        raise RuntimeError("Failure/fix marker already armed")
                state._event(None, "candidate_failure_fix_armed", {
                    "plan_id": plan_id(plan), "image_sha256": plan["image_sha256"],
                    "manifest": manifest,
                })
                event_id = state.db.execute("SELECT last_insert_rowid()").fetchone()[0]
        finally:
            state.db.close()
        return result | {"status": "failure_fix_armed", "execution": "event_recorded",
                         "arm_event_id": event_id}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--state-dir", type=Path,
                        default=Path.home() / ".local/state/runspindle-fleet")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--acknowledge-failure-fix-trial", action="store_true")
    args = parser.parse_args()
    try:
        result = arm_failure_fix(
            json.loads(args.plan.read_text()), json.loads(args.manifest.read_text()),
            args.state_dir, execute=args.execute,
            acknowledge=args.acknowledge_failure_fix_trial,
        )
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError,
            sqlite3.Error) as error:
        result = {"status": "blocked", "execution": "not_run", "reason": str(error)}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("eligible_to_arm_failure_fix", "failure_fix_armed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
