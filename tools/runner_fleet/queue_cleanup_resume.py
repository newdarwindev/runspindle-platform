"""Finish only an exact interrupted candidate cleanup; never create a runner."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Callable, ContextManager

from .candidate import (
    CandidateBackend, State, emit_campaign_marker, idle_host, protected_images,
    receipts, settle_campaign_checkpoint, time_budget, verify_executor,
    verify_image,
)
from .model import config
from .queue_campaign_resume import ExistingWorkManager
from .queue_cleanup_recovery_preflight import inspect_cleanup_resume
from .queue_qualification import OBSERVATION_FIELDS, validate_qualification_plan
from .queue_recovery_preflight import live_service


def resume_cleanup(
    plan: dict[str, Any], state_dir: str | Path, *, acknowledge: bool,
    budget: Callable[[float], ContextManager[None]] = time_budget,
    preflight: Callable[..., dict[str, Any]] = inspect_cleanup_resume,
) -> dict[str, Any]:
    """Continue after verified guest destruction; never replay guest teardown."""
    if acknowledge is not True:
        raise ValueError("Explicit existing-cleanup recovery acknowledgment required")
    cfg = config()
    validate_qualification_plan(plan, cfg)
    observation = {key: plan[key] for key in OBSERVATION_FIELDS}
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed",
                              "runner_admission": "not_started", "reason": reason}
    state_dir = Path(state_dir)
    with ExitStack() as stack:
        try:
            for name in ("manager.lock", "direct-admission.lock"):
                path = state_dir / name
                if path.is_symlink() or not path.is_file():
                    return blocked("Cleanup recovery admission lock unavailable")
                stream = stack.enter_context(path.open("rb"))
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return blocked("Cleanup recovery admission lock unavailable")
        ready = preflight(plan, cfg, state_dir, _locks_held=True)
        if ready.get("status") != "eligible_for_cleanup_recovery_review":
            return blocked("Cleanup recovery preflight blocked: " + ready.get("reason", "unavailable"))
        campaign_id, resource_id = ready["campaign_id"], ready["resource_id"]
        state = State(state_dir)
        checkpoint = state.get("candidate_campaign_checkpoint")
        active = state.active()
        if (not isinstance(checkpoint, dict)
                or checkpoint.get("campaign_id") != campaign_id
                or checkpoint.get("phase") != ready["checkpoint_phase_before"]
                or len(active) != 1 or active[0]["id"] != resource_id
                or active[0]["phase"] != "cleaning"
                or active[0]["details"].get("candidate_cleanup_stage") != ready["stage"]
                or active[0]["slot"] != ready["slot"]
                or active[0]["details"].get("runner_id") != ready["runner_id"]
                or active[0]["runner_name"] != ready["runner_name"]):
            state.db.close()
            return blocked("Cleanup state changed after recovery preflight")
        try:
            manager = ExistingWorkManager(
                cfg, state_dir, CandidateBackend(state, observation, campaign_id),
                float("-inf"),
            )
        except BaseException:
            state.db.close()
            raise
        started = time.time()
        previous_term = signal.getsignal(signal.SIGTERM)
        def interrupted(*_: Any) -> None:
            raise KeyboardInterrupt("Cleanup recovery interrupted")
        signal.signal(signal.SIGTERM, interrupted)
        try:
            with state.transaction():
                state.db.execute("INSERT OR REPLACE INTO control VALUES(?,?)", (
                    "candidate_campaign_checkpoint",
                    json.dumps(checkpoint | {
                        "phase": "recovering_cleanup", "recovery_started_unix": started,
                    }),
                ))
                state._event(None, "candidate_cleanup_recovery_started", {
                    "campaign_id": campaign_id, "resource_id": resource_id,
                    "stage_before": ready["stage"], "mode": "cleanup_existing_only",
                    "checkpoint_phase_before": ready["checkpoint_phase_before"],
                    "at": started,
                })
            emit_campaign_marker("cleanup_resume", {
                "campaign_id": campaign_id, "resource_id": resource_id,
                "stage_before": ready["stage"], "started_unix": started,
            })
            try:
                with budget(observation["cleanup_seconds"]):
                    current = manager.state.active()
                    if len(current) != 1 or current[0]["id"] != resource_id:
                        raise RuntimeError("Cleanup reservation changed")
                    resource = current[0]
                    if ready["stage"] == "candidate_guest_destroyed":
                        manager.remove_registration(resource)
                    elif ready["stage"] != "candidate_runner_removed":
                        raise RuntimeError("Unsupported cleanup recovery stage")
                    current = manager.state.active()
                    if (len(current) != 1 or current[0]["id"] != resource_id
                            or current[0]["details"].get("candidate_cleanup_stage") !=
                            "candidate_runner_removed"):
                        raise RuntimeError("Runner removal effect unavailable")
                    manager.state.update(current[0], "destroyed", cleanup_verified=True)
                    verify_image(observation, state_dir)
                    unchanged = protected_images() == checkpoint["protected_images"]
                    executor_unchanged = verify_executor(observation) == checkpoint["execution_controller"]
                    service_unchanged = (
                        idle_host(manager) == checkpoint["service_before"]
                        and live_service("runspindle-strix-direct.service", user=True) == "inactive"
                    )
                    clean = (unchanged and executor_unchanged and service_unchanged
                             and not manager.state.active())
            except BaseException:
                try:
                    state.set("candidate_campaign_checkpoint", checkpoint | {
                        "phase": "needs_recovery", "recovery_started_unix": started,
                    })
                except Exception:
                    pass
                return blocked("Cleanup recovery effect or final readback uncertain")
            records = receipts(manager.state, campaign_id)
            observed = (len(records) == 1 and records[0]["resource_id"] == resource_id
                        and records[0]["phase"] == "destroyed"
                        and records[0]["cleanup_verified"] is True
                        and records[0]["operational_status"] == "passed"
                        and records[0]["actual_claim"].get("conclusion") == "success"
                        and records[0]["actual_claim"].get("source_trusted") is True)
            report = {
                "status": "passed" if clean and observed else "blocked",
                "reason": "recovered_cleanup" if clean and observed else "cleanup_outcome_unverified",
                "evidence_class": "bounded_candidate_queue_observation",
                "campaign_id": campaign_id, "plan_sha256": checkpoint["plan_sha256"],
                "checkpoint_started_unix": checkpoint["started_unix"],
                "execution_controller": checkpoint["execution_controller"],
                "image_preparation": {key: observation[key] for key in (
                    "image_source_sha", "controller_sha256", "recipe_sha256",
                    "tool_closure_sha256",
                )},
                "assignment_scope": "repository_queue_not_exact_run",
                "qualified_and_rollback_unchanged": unchanged if clean else False,
                "service_unchanged": service_unchanged,
                "drained": state.get("drained"), "ready_for_operator_restore": clean,
                "receipts": records, "cross_guest_probe_attempts": 0,
                "cross_guest_probe_verified": False, "cross_guest_probe_error": None,
                "rollout_qualification": "not_claimed",
                "recovery": {"started_unix": started, "mode": "cleanup_existing_only",
                             "resource_id": resource_id,
                             "stage_before": ready["stage"],
                             "checkpoint_phase_before": ready["checkpoint_phase_before"]},
            }
            output = state_dir / ("candidate-queue-" + campaign_id + ".json")
            descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600)
            with os.fdopen(descriptor, "w") as stream:
                stream.write(json.dumps(report, sort_keys=True, indent=2))
                stream.flush(); os.fsync(stream.fileno())
            directory_descriptor = os.open(state_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
            state.set("candidate_campaign_checkpoint", checkpoint | {
                "phase": "cleaning", "recovery_started_unix": started,
            })
            settle_campaign_checkpoint(
                state, checkpoint, "closed" if clean else "needs_recovery", output,
                recovery_started_unix=started,
            )
            return report
        except BaseException:
            try:
                current = state.get("candidate_campaign_checkpoint")
                if (isinstance(current, dict)
                        and current.get("campaign_id") == campaign_id
                        and current.get("phase") == "recovering_cleanup"):
                    state.set("candidate_campaign_checkpoint", checkpoint | {
                        "phase": "needs_recovery", "recovery_started_unix": started,
                    })
            except Exception:
                pass
            raise
        finally:
            signal.signal(signal.SIGTERM, previous_term)
            manager.state.db.close()
            state.db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--acknowledge-existing-cleanup-recovery", action="store_true")
    args = parser.parse_args()
    try:
        if args.execute:
            print("WARNING: CLEANUP RECOVERY MAY REMOVE ONE EXISTING RUNNER. "
                  "IT NEVER REPLAYS GUEST DESTRUCTION, ADMITS A NEW RUNNER, "
                  "OR QUALIFIES THE IMAGE.", file=sys.stderr)
            result = resume_cleanup(
                json.loads(args.plan.read_text()), args.state_dir,
                acknowledge=args.acknowledge_existing_cleanup_recovery,
            )
        else:
            result = inspect_cleanup_resume(json.loads(args.plan.read_text()), config(), args.state_dir)
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "runner_admission": "not_started", "reason": "Cleanup recovery inputs unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("eligible_for_cleanup_recovery_review", "passed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
