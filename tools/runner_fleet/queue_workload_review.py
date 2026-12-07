"""Independent readback of one candidate queue workload; not fleet acceptance."""

from __future__ import annotations

import hashlib
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .backend import digest, execute
from .manager import gh, pages
from .model import classify_job


class ReviewBlocked(ValueError):
    """A reviewed, nonsecret evidence failure."""


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ReviewBlocked(reason)


def review_workload(
    plan: dict[str, Any],
    campaign: dict[str, Any],
    receipt: dict[str, Any],
    cfg: dict[str, Any],
    state_dir: str | Path,
    expected_repository: str,
    scenario: str | None = None,
    *,
    read_run: Callable[[str, int, int], dict[str, Any]],
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]],
    read_log: Callable[[str, int], bytes],
) -> dict[str, Any]:
    """Return eligible evidence only after exact local and GitHub comparisons."""
    try:
        _require(expected_repository in plan["repositories"], "Repository outside plan")
        target = plan["workload_revisions"][expected_repository]
        scenario = scenario or f"repository-validation:{expected_repository}"
        platform_push = scenario == "platform-ci-push"
        _require(
            (platform_push and expected_repository.endswith("/runspindle-platform"))
            or scenario == f"repository-validation:{expected_repository}",
            "Workload scenario mismatch",
        )
        workflow_path = (
            ".github/workflows/validation.yml" if platform_push else target["workflow_path"]
        )
        job_name = "validation / strix-linux-x64" if platform_push else "strix-linux-x64"
        event = "push" if platform_push else "workflow_dispatch"
        expected_sha = target["sha"]
        _require(bool(re.fullmatch(r"[0-9a-f]{40}", expected_sha)), "Invalid source SHA")
        _require(campaign.get("evidence_class") == "bounded_candidate_queue_observation", "Wrong receipt class")
        _require(campaign.get("status") == "passed", "Campaign did not pass")
        _require(campaign.get("assignment_scope") == "repository_queue_not_exact_run", "Wrong assignment scope")
        _require(campaign.get("qualified_and_rollback_unchanged") is True, "Protected images changed")
        _require(campaign.get("service_unchanged") is True and campaign.get("drained") is True, "Manager state changed")
        _require(campaign.get("rollout_qualification") == "not_claimed", "Observation receipt relabeled")
        preparation = campaign.get("image_preparation", {})
        for key in ("image_source_sha", "controller_sha256", "recipe_sha256", "tool_closure_sha256"):
            _require(preparation.get(key) == plan[key], "Image preparation binding mismatch")
        executor = campaign.get("execution_controller", {})
        _require(executor.get("source_sha") == plan["execution_source_sha"], "Executor revision mismatch")
        _require(executor.get("controller_sha256") == plan["execution_controller_sha256"], "Executor digest mismatch")
        _require(receipt.get("repository") == expected_repository.split("/", 1)[1], "Claimed repository mismatch")
        _require(receipt.get("candidate_sha256") == plan["image_sha256"], "Candidate image mismatch")
        _require(receipt.get("phase") == "destroyed" and receipt.get("cleanup_verified") is True, "Cleanup unverified")
        _require(receipt.get("operational_status") == "passed", "Operational status not passed")
        _require(receipt.get("runner_binding_matches") is True, "Runner binding unverified")
        _require(
            isinstance(receipt.get("resource_id"), str)
            and bool(re.fullmatch(r"[0-9a-f]{32}", receipt["resource_id"])),
            "Invalid resource identity",
        )
        isolation = receipt.get("isolation")
        for key in ("host", "lan", "management", "peer", "internet", "dns", "no_host_mounts", "no_management_credentials", "fresh_workdir", "ipv6_disabled"):
            _require(isinstance(isolation, dict) and isolation.get(key) is True, "Guest isolation or freshness unverified")
        guest = receipt.get("observed_guest")
        _require(isinstance(guest, dict) and guest.get("resource_id") == receipt["resource_id"], "Guest ownership unverified")
        _require(guest.get("ActiveState") == "active" and int(guest.get("MainPID", 0)) > 0, "Guest process unverified")
        claim = receipt.get("actual_claim", {})
        run_id, attempt, job_id = claim.get("run_id"), claim.get("run_attempt"), claim.get("id")
        _require(all(type(x) is int and x > 0 for x in (run_id, attempt, job_id)), "Claim identity incomplete")
        _require(claim.get("head_sha") == expected_sha and claim.get("source_trusted") is True, "Claim source mismatch")
        _require(claim.get("workflow_path") == workflow_path, "Wrong workflow")
        _require(claim.get("event") == event, "Wrong event")
        run = read_run(expected_repository, run_id, attempt)
        _require(run.get("id") == run_id and run.get("run_attempt") == attempt, "GitHub run attempt mismatch")
        _require(run.get("head_sha") == expected_sha and run.get("status") == "completed", "GitHub run state mismatch")
        _require(run.get("path") == claim["workflow_path"], "GitHub workflow mismatch")
        _require(run.get("event") == event and run.get("event") == claim["event"], "GitHub event mismatch")
        branch = run.get("head_branch")
        _require(branch == "main" or (isinstance(branch, str) and branch.startswith("ci/")), "GitHub branch untrusted")
        _require(claim.get("head_branch") == branch, "Claimed branch mismatch")
        _require(branch == target["ref"], "Planned ref mismatch")
        _require(run.get("head_repository", {}).get("full_name") == expected_repository, "GitHub source repository mismatch")
        jobs = read_jobs(expected_repository, run_id, attempt)
        matching = [job for job in jobs if job.get("id") == job_id]
        _require(len(matching) == 1, "Claimed job absent from exact attempt")
        job = matching[0]
        _require(job.get("name") == job_name, "Wrong lane job")
        _require(job.get("runner_id") == receipt.get("registered_runner_id"), "GitHub runner ID mismatch")
        _require(job.get("runner_name") == receipt.get("registered_runner_name"), "GitHub runner name mismatch")
        _require(claim.get("runner_id") == job["runner_id"] and claim.get("runner_name") == job["runner_name"], "Claimed runner mismatch")
        _require(claim.get("status") == job.get("status") and claim.get("conclusion") == job.get("conclusion"), "Claimed outcome mismatch")
        created = job.get("created_at")
        _require(isinstance(created, str) and claim.get("created_at") == created,
                 "Claimed queue creation time differs from GitHub")
        started, completed = job.get("started_at"), job.get("completed_at")
        _require(
            isinstance(started, str) and isinstance(completed, str)
            and claim.get("started_at") == started and claim.get("completed_at") == completed,
            "Claimed job time differs from GitHub",
        )
        created_time = datetime.fromisoformat(created.replace("Z", "+00:00"))
        start_time = datetime.fromisoformat(started.replace("Z", "+00:00"))
        completion_time = datetime.fromisoformat(completed.replace("Z", "+00:00"))
        _require(created_time.tzinfo is not None and start_time.tzinfo is not None
                 and completion_time.tzinfo is not None
                 and created_time <= start_time < completion_time, "Invalid job time interval")
        _require(claim.get("name") == job["name"] and set(claim.get("labels") or []) == set(job.get("labels") or []), "Claimed lane mismatch")
        status, reason = classify_job(job | {"head_sha": expected_sha}, expected_sha, cfg["lanes"]["strix-linux-x64"])
        _require(status == "passed", reason or "Workload did not pass")
        local_log = Path(state_dir) / "resources" / receipt["resource_id"] / "github-job.log"
        log_claim = receipt.get("github_job_log")
        _require(isinstance(log_claim, dict) and log_claim.get("path") == str(local_log), "Job log path missing")
        _require(not local_log.is_symlink() and local_log.is_file(), "Retained job log unavailable")
        _require(digest(local_log) == log_claim.get("sha256"), "Retained job log changed")
        _require(local_log.stat().st_size == log_claim.get("size"), "Retained job log size changed")
        remote_digest = hashlib.sha256(read_log(expected_repository, job_id)).hexdigest()
        _require(remote_digest == log_claim["sha256"], "GitHub job log differs")
    except ReviewBlocked as error:
        return {"status": "blocked", "reason": str(error)}
    except (KeyError, OSError, ValueError, RuntimeError, TypeError, subprocess.SubprocessError) as error:
        return {"status": "blocked", "reason": type(error).__name__}
    return {
        "status": "eligible_workload_evidence",
        "qualification": "not_claimed",
        "repository": expected_repository,
        "scenario": scenario,
        "source_sha": expected_sha,
        "image_sha256": plan["image_sha256"],
        "run_id": run_id,
        "run_attempt": attempt,
        "job_id": job_id,
        "created_at": created,
        "started_at": started,
        "completed_at": completed,
        "runner_id": job["runner_id"],
        "campaign_id": campaign["campaign_id"],
    }


def live_run(repository: str, run_id: int, attempt: int) -> dict[str, Any]:
    return gh(f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}")


def live_jobs(repository: str, run_id: int, attempt: int) -> list[dict[str, Any]]:
    return pages(f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")


def live_log(repository: str, job_id: int) -> bytes:
    return execute(["gh", "api", f"repos/{repository}/actions/jobs/{job_id}/logs"], timeout=60).stdout.encode()
