"""Independent read-only review of a deliberately failing job and its fix."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .backend import digest
from .manager import gh
from .model import config
from .queue_cleanup_review import review_cleanup
from .queue_failure_fix_arm import plan_id, validate_manifest
from .queue_qualification import OBSERVATION_FIELDS, validate_qualification_plan
from .queue_workflow_preflight import _source, _workflow
from .queue_workload_review import live_jobs, live_log, live_run, review_workload
from .state import _validate_schema


def _timestamp(value: str) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("GitHub job time is naive")
    return parsed.timestamp()


def _observation_digest(plan: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        {key: plan[key] for key in OBSERVATION_FIELDS},
        sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()


def _campaign_identity(
    campaign: dict[str, Any], receipt: dict[str, Any], plan: dict[str, Any],
    *, failed: bool,
) -> bool:
    return (
        campaign.get("status") == ("blocked" if failed else "passed")
        and campaign.get("reason") == "completed"
        and campaign.get("evidence_class") == "bounded_candidate_queue_observation"
        and campaign.get("assignment_scope") == "repository_queue_not_exact_run"
        and campaign.get("rollout_qualification") == "not_claimed"
        and campaign.get("qualified_and_rollback_unchanged") is True
        and campaign.get("service_unchanged") is True
        and campaign.get("drained") is True
        and campaign.get("max_reservations") == 1
        and campaign.get("ready_for_operator_restore") is True
        and campaign.get("plan_sha256") == _observation_digest(plan)
        and campaign.get("execution_controller") == {
            "source_sha": plan["execution_source_sha"],
            "controller_sha256": plan["execution_controller_sha256"],
        }
        and campaign.get("image_preparation") == {
            key: plan[key] for key in (
                "image_source_sha", "controller_sha256", "recipe_sha256", "tool_closure_sha256"
            )
        }
        and campaign.get("receipts") == [receipt]
        and receipt.get("candidate_sha256") == plan["image_sha256"]
        and receipt.get("phase") == "destroyed"
        and receipt.get("cleanup_verified") is True
        and receipt.get("runner_binding_matches") is True
        and receipt.get("operational_status") == ("failed" if failed else "passed")
        and (not failed or receipt.get("cleanup_reason") == "job failure")
    )


def _step(job: dict[str, Any], name: str, conclusion: str) -> bool:
    steps = job.get("steps")
    matching = [step for step in steps if isinstance(step, dict) and step.get("name") == name] if isinstance(steps, list) else []
    return len(matching) == 1 and matching[0].get("status") == "completed" and matching[0].get("conclusion") == conclusion


def _failure_job(
    plan: dict[str, Any], manifest: dict[str, Any], campaign: dict[str, Any],
    receipt: dict[str, Any], state_dir: str | Path, *,
    read_run: Callable[[str, int, int], dict[str, Any]],
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]],
    read_log: Callable[[str, int], bytes],
) -> dict[str, Any]:
    repository = manifest["repository"]
    claim = receipt.get("actual_claim")
    if not isinstance(claim, dict):
        raise ValueError("Failed job claim unavailable")
    run_id, attempt, job_id = (claim.get(key) for key in ("run_id", "run_attempt", "id"))
    if (any(type(value) is not int or value <= 0 for value in (run_id, attempt, job_id))
            or attempt != 1 or receipt.get("repository") != repository.split("/", 1)[1]
            or claim.get("source_trusted") is not True
            or claim.get("head_sha") != manifest["failure_sha"]
            or claim.get("head_branch") != manifest["ref"]
            or claim.get("workflow_path") != manifest["workflow_path"]
            or claim.get("event") != "workflow_dispatch"
            or claim.get("status") != "completed"
            or claim.get("conclusion") != "failure"
            or claim.get("runner_id") != receipt.get("registered_runner_id")
            or claim.get("runner_name") != receipt.get("registered_runner_name")):
        raise ValueError("Deliberate failed claim identity differs")
    run = read_run(repository, run_id, attempt)
    if (run.get("id") != run_id or run.get("run_attempt") != 1
            or run.get("head_sha") != manifest["failure_sha"]
            or run.get("head_branch") != manifest["ref"]
            or run.get("path") != manifest["workflow_path"]
            or run.get("event") != "workflow_dispatch"
            or run.get("status") != "completed"
            or run.get("head_repository", {}).get("full_name") != repository):
        raise ValueError("Deliberate failed GitHub run differs")
    matches = [job for job in read_jobs(repository, run_id, attempt)
               if job.get("id") == job_id]
    if len(matches) != 1:
        raise ValueError("Deliberate failed job absent from exact attempt")
    job = matches[0]
    if (job.get("name") != "strix-linux-x64"
            or set(job.get("labels") or []) != set(config()["lanes"]["strix-linux-x64"]["labels"])
            or job.get("status") != "completed" or job.get("conclusion") != "failure"
            or job.get("runner_id") != receipt.get("registered_runner_id")
            or job.get("runner_name") != receipt.get("registered_runner_name")
            or not _step(job, manifest["step_name"], "failure")
            or any(claim.get(key) != job.get(key) for key in (
                "name", "labels", "status", "conclusion", "created_at",
                "started_at", "completed_at",
            ))):
        raise ValueError("Expected failure step or assigned runner differs")
    times = [_timestamp(job[key]) for key in ("created_at", "started_at", "completed_at")]
    if not times[0] <= times[1] < times[2]:
        raise ValueError("Failed job interval unavailable")
    log_path = Path(state_dir) / "resources" / receipt["resource_id"] / "github-job.log"
    log_claim = receipt.get("github_job_log")
    if (not isinstance(log_claim, dict) or log_claim.get("path") != str(log_path)
            or log_path.is_symlink() or not log_path.is_file()
            or digest(log_path) != log_claim.get("sha256")
            or log_path.stat().st_size != log_claim.get("size")):
        raise ValueError("Retained deliberate failure log unavailable")
    remote_log = read_log(repository, job_id)
    if (not isinstance(remote_log, bytes)
            or hashlib.sha256(remote_log).hexdigest() != log_claim["sha256"]
            or manifest["marker"].encode() not in remote_log):
        raise ValueError("Failure marker absent from exact GitHub log")
    isolation = receipt.get("isolation")
    if not isinstance(isolation, dict) or any(isolation.get(key) is not True for key in (
        "host", "lan", "management", "peer", "internet", "dns", "no_host_mounts",
        "no_management_credentials", "fresh_workdir", "ipv6_disabled",
    )):
        raise ValueError("Failed job guest isolation unavailable")
    guest = receipt.get("observed_guest")
    if (not isinstance(guest, dict) or guest.get("resource_id") != receipt["resource_id"]
            or guest.get("ActiveState") != "active" or int(guest.get("MainPID", 0)) <= 0):
        raise ValueError("Failed job guest ownership unavailable")
    return {"repository": repository, "run_id": run_id, "run_attempt": attempt,
            "job_id": job_id, "runner_id": job["runner_id"],
            "started_at": job["started_at"], "completed_at": job["completed_at"]}


def review_failure_fix(
    plan: dict[str, Any], manifest: dict[str, Any], arm_event_id: int,
    failed_campaign: dict[str, Any], failed_receipt: dict[str, Any],
    fixed_campaign: dict[str, Any], fixed_receipt: dict[str, Any],
    cfg: dict[str, Any], state_dir: str | Path, *,
    read_api: Callable[[str], dict[str, Any]] = gh,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    read_log: Callable[[str, int], bytes] = live_log,
    review_fixed: Callable[..., dict[str, Any]] = review_workload,
    review_teardown: Callable[..., dict[str, Any]] = review_cleanup,
) -> dict[str, Any]:
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        validate_qualification_plan(plan, cfg)
        validate_manifest(manifest, plan)
        if (type(arm_event_id) is not int or arm_event_id <= 0
                or failed_campaign.get("campaign_id") == fixed_campaign.get("campaign_id")
                or failed_receipt.get("resource_id") == fixed_receipt.get("resource_id")
                or not _campaign_identity(failed_campaign, failed_receipt, plan, failed=True)
                or not _campaign_identity(fixed_campaign, fixed_receipt, plan, failed=False)):
            return blocked("Distinct clean failure and fix campaigns unavailable")
        repository = manifest["repository"]
        ref = read_api(f"repos/{repository}/git/ref/heads/{manifest['ref']}")
        if ref.get("object", {}).get("sha") != manifest["fix_sha"]:
            return blocked("Reviewed failure/fix ref is not fixed revision")
        comparison = read_api(
            f"repos/{repository}/compare/{manifest['failure_sha']}...{manifest['fix_sha']}"
        )
        files = comparison.get("files")
        commits = comparison.get("commits")
        if (comparison.get("status") != "ahead" or comparison.get("ahead_by") != 1
                or comparison.get("behind_by") != 0
                or comparison.get("base_commit", {}).get("sha") != manifest["failure_sha"]
                or comparison.get("merge_base_commit", {}).get("sha") != manifest["failure_sha"]
                or not isinstance(commits, list) or len(commits) != 1
                or commits[0].get("sha") != manifest["fix_sha"]
                or not isinstance(files, list) or len(files) != 1
                or files[0].get("filename") != manifest["changed_file"]
                or files[0].get("status") != "modified"
                or not isinstance(files[0].get("patch"), str)
                or hashlib.sha256(files[0]["patch"].encode()).hexdigest() != manifest["patch_sha256"]):
            return blocked("Fix is not the exact reviewed one-file descendant")
        for sha in (manifest["failure_sha"], manifest["fix_sha"]):
            workflow = _source(read_api(
                f"repos/{repository}/contents/{manifest['workflow_path']}?ref={sha}"
            ))
            _workflow(workflow, push=False)
            changed = _source(read_api(
                f"repos/{repository}/contents/{manifest['changed_file']}?ref={sha}"
            ))
            if manifest["marker"] not in changed:
                return blocked("Trial marker missing from exact source")
        failed = _failure_job(
            plan, manifest, failed_campaign, failed_receipt, state_dir,
            read_run=read_run, read_jobs=read_jobs, read_log=read_log,
        )
        failure_cleanup = review_teardown(
            failed_campaign, failed_receipt, state_dir, cfg["owner"],
            expected_campaign_status="blocked",
        )
        if (failure_cleanup.get("status") != "eligible_cleanup_evidence"
                or failure_cleanup.get("resource_id") != failed_receipt["resource_id"]
                or failure_cleanup.get("runner_id") != failed["runner_id"]
                or failure_cleanup.get("repository") != repository):
            return blocked("Deliberate failed job cleanup unavailable")
        trial_plan = plan | {"workload_revisions": plan["workload_revisions"] | {
            repository: {"ref": manifest["ref"], "sha": manifest["fix_sha"],
                         "workflow_path": manifest["workflow_path"]}
        }}
        fixed = review_fixed(
            trial_plan, fixed_campaign, fixed_receipt, cfg, state_dir, repository,
            read_run=read_run, read_jobs=read_jobs, read_log=read_log,
        )
        fixed_cleanup = review_teardown(fixed_campaign, fixed_receipt, state_dir, cfg["owner"])
        if (fixed.get("status") != "eligible_workload_evidence"
                or fixed.get("repository") != repository
                or fixed.get("source_sha") != manifest["fix_sha"]
                or fixed.get("campaign_id") != fixed_campaign["campaign_id"]
                or fixed_cleanup.get("status") != "eligible_cleanup_evidence"
                or fixed_cleanup.get("resource_id") != fixed_receipt["resource_id"]
                or fixed_cleanup.get("runner_id") != fixed.get("runner_id")
                or fixed_cleanup.get("repository") != repository):
            return blocked("Reviewed fix job or cleanup unavailable")
        fixed_claim = fixed_receipt["actual_claim"]
        if (fixed_claim.get("run_attempt") != 1
                or (failed["repository"], failed["run_id"], failed["run_attempt"], failed["job_id"])
                == (fixed["repository"], fixed["run_id"], fixed["run_attempt"], fixed["job_id"])):
            return blocked("Failure and fix must be distinct first attempts")
        fixed_jobs = [job for job in read_jobs(repository, fixed["run_id"], 1)
                      if job.get("id") == fixed["job_id"]]
        if len(fixed_jobs) != 1 or not _step(fixed_jobs[0], manifest["step_name"], "success"):
            return blocked("Expected fixed step did not pass")
        fixed_log = read_log(repository, fixed["job_id"])
        if not isinstance(fixed_log, bytes) or manifest["marker"].encode() not in fixed_log:
            return blocked("Fix marker absent from exact GitHub log")
        path = Path(state_dir) / "fleet.sqlite"
        if path.is_symlink() or not path.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            arm = db.execute("SELECT * FROM events WHERE id=?", (arm_event_id,)).fetchone()
            if arm is None or arm["kind"] != "candidate_failure_fix_armed" or arm["resource"] is not None:
                return blocked("Pretrial arm event unavailable")
            armed = json.loads(arm["details"])
            if (armed.get("plan_id") != plan_id(plan)
                    or armed.get("image_sha256") != plan["image_sha256"]
                    or armed.get("manifest") != manifest):
                return blocked("Trial was not armed with the exact manifest")
            ids = (failed_receipt["resource_id"], fixed_receipt["resource_id"])
            events = []
            for identity in ids:
                row = db.execute(
                    "SELECT id FROM events WHERE resource=? AND kind='reserved'", (identity,)
                ).fetchall()
                destroyed = db.execute(
                    "SELECT id FROM events WHERE resource=? AND kind='destroyed'", (identity,)
                ).fetchall()
                if len(row) != 1 or len(destroyed) != 1:
                    return blocked("Failure/fix reservation or cleanup event unavailable")
                events.append((row[0][0], destroyed[0][0]))
            if not arm_event_id < events[0][0] < events[0][1] < events[1][0] < events[1][1]:
                return blocked("Failure and fix did not follow the armed order")
            for campaign in (failed_campaign, fixed_campaign):
                campaign_id = campaign["campaign_id"]
                receipt_path = Path(state_dir) / f"candidate-queue-{campaign_id}.json"
                if (receipt_path.is_symlink() or not receipt_path.is_file()
                        or json.loads(receipt_path.read_text()) != campaign):
                    return blocked("Retained campaign receipt changed")
                settled = [json.loads(row[0]) for row in db.execute(
                    "SELECT details FROM events WHERE kind='candidate_checkpoint_settled'"
                ) if json.loads(row[0]).get("campaign_id") == campaign_id]
                if (len(settled) != 1
                        or settled[0].get("checkpoint", {}).get("phase") != "closed"
                        or settled[0]["checkpoint"].get("max_reservations") != 1
                        or settled[0]["checkpoint"].get("receipt_sha256") != digest(receipt_path)
                        or settled[0]["checkpoint"].get("plan_sha256") != campaign["plan_sha256"]):
                    return blocked("Failure/fix campaign settlement unavailable")
        if (not _timestamp(failed["completed_at"]) <= _timestamp(fixed["started_at"])):
            return blocked("Fix job started before the observed failure completed")
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError,
            sqlite3.Error, UnicodeError):
        return blocked("Independent failure/fix readback failed")
    return {"status": "eligible_failure_fix_evidence", "qualification": "not_claimed",
            "repository": repository, "manifest": manifest,
            "campaign_ids": [failed_campaign["campaign_id"], fixed_campaign["campaign_id"]],
            "resource_ids": [failed_receipt["resource_id"], fixed_receipt["resource_id"]],
            "jobs": [failed, fixed]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--arm-event-id", required=True, type=int)
    parser.add_argument("--failure-campaign", required=True, type=Path)
    parser.add_argument("--failure-resource-id", required=True)
    parser.add_argument("--fix-campaign", required=True, type=Path)
    parser.add_argument("--fix-resource-id", required=True)
    parser.add_argument("--state-dir", type=Path,
                        default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text())
        manifest = json.loads(args.manifest.read_text())
        failed_campaign = json.loads(args.failure_campaign.read_text())
        fixed_campaign = json.loads(args.fix_campaign.read_text())
        failed = [r for r in failed_campaign["receipts"] if r.get("resource_id") == args.failure_resource_id]
        fixed = [r for r in fixed_campaign["receipts"] if r.get("resource_id") == args.fix_resource_id]
        report = review_failure_fix(
            plan, manifest, args.arm_event_id, failed_campaign, failed[0],
            fixed_campaign, fixed[0], config(), args.state_dir,
        ) if len(failed) == len(fixed) == 1 else {"status": "blocked", "qualification": "not_claimed",
                                               "reason": "Selected trial resource unavailable"}
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        report = {"status": "blocked", "qualification": "not_claimed",
                  "reason": "Failure/fix inputs unavailable"}
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "eligible_failure_fix_evidence" else 2


if __name__ == "__main__":
    raise SystemExit(main())
