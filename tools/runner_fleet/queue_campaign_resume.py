"""Resume only existing work from an exact interrupted candidate campaign."""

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

from .backend import digest
from .candidate import (
    CandidateBackend, QueueManager, State, cleanup_campaign, idle_host,
    emit_campaign_marker, protected_images, receipts, time_budget,
    verify_executor, verify_image,
)
from .model import config
from .queue_qualification import OBSERVATION_FIELDS, validate_qualification_plan
from .queue_recovery_preflight import inspect_resume, live_service


class ExistingWorkManager(QueueManager):
    """Recovery may advance owned work, but can never reserve another job."""

    def can_admit(self) -> bool:
        return False

    def reserve_job(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("Recovery cannot admit another runner")


def resume_existing_work(
    plan: dict[str, Any], state_dir: str | Path, *, acknowledge: bool,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    budget: Callable[[float], ContextManager[None]] = time_budget,
    preflight: Callable[..., dict[str, Any]] = inspect_resume,
) -> dict[str, Any]:
    """Never register new runners; keep uncertain effects blocked for review."""
    if acknowledge is not True:
        raise ValueError("Explicit existing-campaign recovery acknowledgment required")
    cfg = config()
    validate_qualification_plan(plan, cfg)
    observation = {key: plan[key] for key in OBSERVATION_FIELDS}
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed",
                              "runner_admission": "not_started", "reason": reason}
    with ExitStack() as stack:
        try:
            for name in ("manager.lock", "direct-admission.lock"):
                path = Path(state_dir) / name
                if path.is_symlink() or not path.is_file():
                    return blocked("Recovery admission lock unavailable")
                stream = stack.enter_context(path.open("rb"))
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return blocked("Recovery admission lock unavailable")
        ready = preflight(plan, cfg, state_dir, _locks_held=True)
        if ready.get("status") != "eligible_for_recovery_review":
            return blocked("Recovery preflight blocked: " + ready.get("reason", "unavailable"))
        campaign_id = ready["campaign_id"]
        state = State(state_dir)
        checkpoint = state.get("candidate_campaign_checkpoint")
        active_before = state.active()
        if (not isinstance(checkpoint, dict) or checkpoint.get("phase") != "active"
                or checkpoint.get("campaign_id") != campaign_id
                or not isinstance(ready.get("active_resources"), list)
                or any(not isinstance(identity, str)
                       for identity in ready["active_resources"])
                or sorted(resource["id"] for resource in active_before) !=
                sorted(ready["active_resources"])
                or any(resource["phase"] != "running"
                       or resource["details"].get("candidate_campaign") != campaign_id
                       for resource in active_before)):
            state.db.close()
            return blocked("Campaign changed after recovery preflight")
        try:
            manager = ExistingWorkManager(
                cfg, state_dir, CandidateBackend(state, observation, campaign_id),
                float("-inf"), clock,
            )
        except BaseException:
            state.db.close()
            raise
        manager.admission_end = float("-inf")
        manager.arm_deadline = lambda: None
        started = time.time()
        reason = "recovered_existing_work"
        clean = False
        old_handlers = {}
        try:
            with state.transaction():
                state.db.execute("INSERT OR REPLACE INTO control VALUES(?,?)", (
                    "candidate_campaign_checkpoint",
                    json.dumps(checkpoint | {
                        "phase": "recovering_work", "recovery_started_unix": started,
                    }),
                ))
                state._event(None, "candidate_recovery_started", {
                    "campaign_id": campaign_id,
                    "resource_ids": ready["active_resources"],
                    "mode": "existing_work_only",
                    "at": started,
                })
            emit_campaign_marker("resume", {
                "campaign_id": campaign_id,
                "resource_ids": ready["active_resources"],
                "started_unix": started,
            })
            for sig in (signal.SIGTERM, signal.SIGINT):
                old_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, lambda *args: setattr(manager, "stopping", True))
            try:
                active = state.active()
                deadlines = [r["details"]["candidate_job_deadline"] for r in active]
                remaining = min(deadlines) - time.time()
                if remaining <= 0 or remaining > 900:
                    raise RuntimeError("Recovered work deadline unavailable")
                with budget(remaining):
                    while not manager.stopping and state.active():
                        manager.tick()
                        if state.get("error") or any(r["phase"] == "uncertain" for r in state.active()):
                            reason = "uncertain_lifecycle"
                            break
                        if state.active():
                            sleep(min(cfg["poll_seconds"], 2))
                    if manager.stopping:
                        reason = "recovery_interrupted"
            except BaseException:
                reason = "recovery_execution_uncertain"
            finally:
                manager.stopping = True
                try:
                    state.set("candidate_campaign_checkpoint", checkpoint | {
                        "phase": "cleaning", "recovery_started_unix": started,
                    })
                except Exception:
                    reason = "recovery_cleanup_uncertain"
                try:
                    with budget(observation["cleanup_seconds"]):
                        cleanup_campaign(manager, campaign_id)
                except BaseException:
                    reason = "recovery_cleanup_uncertain"
                    for resource in state.active():
                        if resource["details"].get("candidate_campaign") == campaign_id:
                            state.update(resource, "uncertain",
                                         error="Recovery cleanup deadline or failure")
            try:
                verify_image(observation, state_dir)
                unchanged = protected_images() == checkpoint["protected_images"]
                executor_unchanged = verify_executor(observation) == checkpoint["execution_controller"]
                service_unchanged = (idle_host(manager) == checkpoint["service_before"]
                                     and live_service("runspindle-strix-direct.service", user=True) == "inactive")
                clean = unchanged and executor_unchanged and service_unchanged and not state.active()
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
                clean = service_unchanged = False
            records = receipts(state, campaign_id)
            observed = bool(records) and all(
                row["phase"] == "destroyed" and row["cleanup_verified"] is True
                and row["operational_status"] == "passed"
                and row["actual_claim"].get("conclusion") == "success"
                and row["actual_claim"].get("source_trusted") is True
                for row in records
            )
            report = {
                "status": "passed" if clean and observed and reason == "recovered_existing_work"
                          else "blocked",
                "reason": reason, "evidence_class": "bounded_candidate_queue_observation",
                "campaign_id": campaign_id, "plan_sha256": checkpoint["plan_sha256"],
                "checkpoint_started_unix": checkpoint["started_unix"],
                "execution_controller": checkpoint["execution_controller"],
                "image_preparation": {key: observation[key] for key in (
                    "image_source_sha", "controller_sha256", "recipe_sha256", "tool_closure_sha256",
                )},
                "assignment_scope": "repository_queue_not_exact_run",
                "qualified_and_rollback_unchanged": unchanged if clean else False,
                "service_unchanged": service_unchanged,
                "drained": state.get("drained"),
                "ready_for_operator_restore": clean, "receipts": records,
                "cross_guest_probe_attempts": 0, "cross_guest_probe_verified": False,
                "cross_guest_probe_error": None, "rollout_qualification": "not_claimed",
                "recovery": {"started_unix": started, "mode": "existing_work_only",
                             "resource_ids": ready["active_resources"],
                             "checkpoint_phase_before": "active"},
            }
            output = Path(state_dir) / ("candidate-queue-" + campaign_id + ".json")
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
                "phase": "closed" if clean else "needs_recovery",
                "recovery_started_unix": started, "receipt_sha256": digest(output),
            })
            return report
        finally:
            for sig, previous in old_handlers.items():
                signal.signal(sig, previous)
            manager.state.db.close()
            state.db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--acknowledge-existing-runner-recovery", action="store_true")
    args = parser.parse_args()
    try:
        if args.execute:
            print("WARNING: RECOVERY CONTROLS EXISTING CANDIDATE GUESTS AND RUNNERS. "
                  "IT ADMITS NO NEW RUNNER, PRESERVES UNCERTAIN STATE, AND DOES NOT "
                  "QUALIFY OR PROMOTE THE IMAGE.", file=sys.stderr)
            result = resume_existing_work(
                json.loads(args.plan.read_text()), args.state_dir,
                acknowledge=args.acknowledge_existing_runner_recovery,
            )
        else:
            result = inspect_resume(json.loads(args.plan.read_text()), config(), args.state_dir)
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "runner_admission": "not_started", "reason": "Recovery inputs unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("eligible_for_recovery_review", "passed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
