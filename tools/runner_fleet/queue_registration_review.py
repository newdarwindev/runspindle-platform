"""Read-only live registration-cleanup cell; no image qualification verdict."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .queue_cleanup_review import live_registrations, live_slot, review_cleanup
from .queue_workload_review import live_jobs, live_log, live_run, review_workload


def review_registration_cleanup(
    plan: dict[str, Any], campaign: dict[str, Any], receipt: dict[str, Any],
    cfg: dict[str, Any], state_dir: str | Path,
    *,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    read_log: Callable[[str, int], bytes] = live_log,
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = live_registrations,
) -> dict[str, Any]:
    """Require a distinct attributed live job plus independent teardown readback."""
    blocked = lambda reason: {
        "scenario": "registration-cleanup", "status": "blocked",
        "qualification": "not_claimed", "reason": reason,
    }
    try:
        repository = cfg["owner"] + "/" + receipt["repository"]
        if repository not in plan["repositories"]:
            return blocked("Repository outside qualification plan")
        workload = review_workload(
            plan, campaign, receipt, cfg, state_dir, repository,
            read_run=read_run, read_jobs=read_jobs, read_log=read_log,
        )
        if workload["status"] != "eligible_workload_evidence":
            return blocked("Attributed live workload unavailable: " + workload.get("reason", "blocked"))
        cleanup = review_cleanup(
            campaign, receipt, state_dir, cfg["owner"],
            observe_slot=observe_slot, registrations=registrations,
        )
        if cleanup["status"] != "eligible_cleanup_evidence":
            return blocked("Independent cleanup unavailable: " + cleanup.get("reason", "blocked"))
        if (
            cleanup["repository"] != workload["repository"]
            or cleanup["campaign_id"] != workload["campaign_id"]
            or cleanup["runner_id"] != workload["runner_id"]
            or cleanup["resource_id"] != receipt["resource_id"]
        ):
            return blocked("Workload and teardown identities differ")
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return blocked("Registration cleanup readback failed")
    return {
        "scenario": "registration-cleanup", "status": "eligible_fault_evidence",
        "qualification": "not_claimed", "repository": repository,
        "campaign_id": cleanup["campaign_id"], "resource_id": cleanup["resource_id"],
        "run_id": workload["run_id"], "run_attempt": workload["run_attempt"],
        "job_id": workload["job_id"], "runner_id": cleanup["runner_id"],
    }
