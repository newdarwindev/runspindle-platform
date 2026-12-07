"""Read-only candidate workload ledger; fault acceptance remains blocked.

Selections identify retained raw queue receipts by campaign and resource ID.
Every selected job is rechecked against its exact GitHub run attempt and log.
No workload-only result can qualify or promote the image.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable

from .model import config
from .queue_architecture_review import review_architecture_exclusion
from .queue_cancellation_review import review_cancellation
from .queue_drain_review import review_drain_resume
from .queue_cleanup_review import review_cleanup
from .queue_fairness_review import review_fairness
from .queue_failure_fix_arm import validate_manifest
from .queue_failure_fix_review import review_failure_fix
from .queue_guest_loss_review import review_guest_loss
from .queue_isolation_review import review_isolation
from .queue_qualification import FAULT_SCENARIOS, validate_qualification_plan
from .queue_registration_review import review_registration_cleanup
from .queue_restart_work_review import review_restart_work
from .queue_restart_cleanup_review import review_restart_cleanup
from .queue_workload_review import live_jobs, live_log, live_run, review_workload


def plan_id(plan: dict[str, Any]) -> str:
    canonical = json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()


def workload_scenarios(plan: dict[str, Any]) -> list[str]:
    return ["platform-ci-push", *(f"repository-validation:{r}" for r in plan["repositories"])]


def review_selection(
    plan: dict[str, Any], selection: dict[str, Any], cfg: dict[str, Any],
    state_dir: str | Path,
    *,
    read_run: Callable[[str, int, int], dict[str, Any]] = live_run,
    read_jobs: Callable[[str, int, int], list[dict[str, Any]]] = live_jobs,
    read_log: Callable[[str, int], bytes] = live_log,
) -> dict[str, Any]:
    """Report exact workload and cleanup coverage without qualifying an image."""
    validate_qualification_plan(plan, cfg)
    if (
        not isinstance(selection, dict)
        or set(selection) != {"schema_version", "plan_id", "image_sha256", "workloads", "faults"}
        or selection["schema_version"] != 11
        or selection["plan_id"] != plan_id(plan)
        or selection["image_sha256"] != plan["image_sha256"]
        or not isinstance(selection["workloads"], list)
        or not isinstance(selection["faults"], list)
    ):
        raise ValueError("Selection is not bound to the exact qualification plan")
    expected = workload_scenarios(plan)
    selected: dict[str, dict[str, Any]] = {}
    used_resources: set[tuple[str, str]] = set()
    for item in selection["workloads"]:
        if not isinstance(item, dict) or set(item) != {"scenario", "campaign_id", "resource_id"}:
            raise ValueError("Invalid workload selection")
        scenario, campaign_id, resource_id = (item[k] for k in ("scenario", "campaign_id", "resource_id"))
        if (
            scenario not in expected
            or scenario in selected
            or not isinstance(campaign_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", campaign_id)
            or not isinstance(resource_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", resource_id)
            or (campaign_id, resource_id) in used_resources
        ):
            raise ValueError("Duplicate, foreign or malformed workload identity")
        selected[scenario] = item
        used_resources.add((campaign_id, resource_id))
    selected_faults: dict[str, dict[str, Any]] = {}
    for item in selection["faults"]:
        if not isinstance(item, dict):
            raise ValueError("Invalid fault selection")
        scenario, campaign_id = item.get("scenario"), item.get("campaign_id")
        fairness = scenario == "two-slot-capacity-fairness"
        isolation = scenario == "guest-freshness-isolation"
        architecture = scenario == "incompatible-architecture-exclusion"
        restart_work = scenario == "manager-restart-during-work"
        restart_cleanup = scenario == "manager-restart-during-cleanup"
        drain = scenario == "drain-resume"
        failure_fix = scenario == "deliberate-failure-fix"
        expected_keys = ({"scenario", "campaign_id", "resource_ids", "selection_event_id"}
                         if fairness else {"scenario", "campaign_id", "resource_ids"}
                         if isolation else {"scenario", "campaign_id", "resource_id",
                                            "selection_event_id", "negative_repository",
                                            "negative_run_id", "negative_attempt", "negative_job_id"}
                         if architecture else {"scenario", "campaign_id", "resource_id",
                                               "before_log", "after_log"}
                         if restart_work or restart_cleanup else
                         {"scenario", "campaign_id", "resource_ids", "pause_event_id",
                          "queue_event_id", "resume_event_id"}
                         if drain else
                         {"scenario", "campaign_id", "resource_id", "failure_campaign_id",
                          "failure_resource_id", "arm_event_id", "manifest"}
                         if failure_fix else
                         {"scenario", "campaign_id", "resource_id"})
        if set(item) != expected_keys:
            raise ValueError("Invalid fault selection")
        resource_ids = item["resource_ids"] if fairness or isolation or drain else [item["resource_id"]]
        if (
            scenario not in FAULT_SCENARIOS
            or scenario in selected_faults
            or not isinstance(campaign_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", campaign_id)
            or not isinstance(resource_ids, list)
            or len(resource_ids) != (3 if fairness else 2 if isolation or drain else 1)
            or any(not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{32}", identity)
                   for identity in resource_ids)
            or len(set(resource_ids)) != len(resource_ids)
            or any((campaign_id, identity) in used_resources for identity in resource_ids)
            or (fairness and (type(item["selection_event_id"]) is not int
                              or item["selection_event_id"] <= 0))
            or (drain and any(type(item[key]) is not int or item[key] <= 0 for key in
                              ("pause_event_id", "queue_event_id", "resume_event_id")))
            or (failure_fix and (
                not isinstance(item["failure_campaign_id"], str)
                or not re.fullmatch(r"[0-9a-f]{32}", item["failure_campaign_id"])
                or not isinstance(item["failure_resource_id"], str)
                or not re.fullmatch(r"[0-9a-f]{32}", item["failure_resource_id"])
                or item["failure_campaign_id"] == campaign_id
                or (item["failure_campaign_id"], item["failure_resource_id"]) in used_resources
                or type(item["arm_event_id"]) is not int or item["arm_event_id"] <= 0
            ))
            or (architecture and (
                type(item["selection_event_id"]) is not int or item["selection_event_id"] <= 0
                or item["negative_repository"] not in plan["repositories"]
                or any(type(item[key]) is not int or item[key] <= 0 for key in
                       ("negative_run_id", "negative_attempt", "negative_job_id"))
            ))
        ):
            raise ValueError("Duplicate, foreign or malformed fault identity")
        if failure_fix:
            validate_manifest(item["manifest"], plan)
            used_resources.add((item["failure_campaign_id"], item["failure_resource_id"]))
        selected_faults[scenario] = item
        used_resources.update((campaign_id, identity) for identity in resource_ids)
    rows: list[dict[str, Any]] = []
    used_jobs: set[tuple[str, int, int, int]] = set()
    for scenario in expected:
        item = selected.get(scenario)
        if item is None:
            rows.append({"scenario": scenario, "status": "blocked", "reason": "No selected live receipt"})
            continue
        repository = (
            cfg["owner"] + "/runspindle-platform"
            if scenario == "platform-ci-push" else scenario.split(":", 1)[1]
        )
        path = Path(state_dir) / f"candidate-queue-{item['campaign_id']}.json"
        try:
            if path.is_symlink() or not path.is_file():
                raise ValueError("Retained campaign receipt unavailable")
            campaign = json.loads(path.read_text())
            if campaign.get("campaign_id") != item["campaign_id"]:
                raise ValueError("Retained campaign identity mismatch")
            matches = [r for r in campaign.get("receipts", []) if r.get("resource_id") == item["resource_id"]]
            if len(matches) != 1:
                raise ValueError("Selected resource receipt is ambiguous or absent")
            result = review_workload(
                plan, campaign, matches[0], cfg, state_dir, repository,
                scenario=scenario, read_run=read_run, read_jobs=read_jobs, read_log=read_log,
            )
            result["scenario"] = scenario
            if result["status"] == "eligible_workload_evidence":
                cleanup = review_cleanup(campaign, matches[0], state_dir, cfg["owner"])
                if cleanup["status"] != "eligible_cleanup_evidence":
                    raise ValueError("Independent cleanup unavailable: " + cleanup.get("reason", "blocked"))
                if (
                    cleanup["repository"] != result["repository"]
                    or cleanup["campaign_id"] != result["campaign_id"]
                    or cleanup["resource_id"] != item["resource_id"]
                    or cleanup["runner_id"] != result["runner_id"]
                ):
                    raise ValueError("Workload and teardown identities differ")
                identity = (repository, result["run_id"], result["run_attempt"], result["job_id"])
                if identity in used_jobs:
                    raise ValueError("Live GitHub job reused for another acceptance cell")
                used_jobs.add(identity)
            rows.append(result)
        except (AttributeError, OSError, ValueError, TypeError, KeyError) as error:
            rows.append({"scenario": scenario, "status": "blocked", "reason": str(error) if isinstance(error, ValueError) else type(error).__name__})
    faults: list[dict[str, Any]] = []
    for name in FAULT_SCENARIOS:
        item = selected_faults.get(name)
        if name not in ("registration-cleanup", "cancellation", "guest-loss", "two-slot-capacity-fairness", "guest-freshness-isolation",
                        "incompatible-architecture-exclusion", "manager-restart-during-work",
                        "manager-restart-during-cleanup", "drain-resume", "deliberate-failure-fix"):
            faults.append({"scenario": name, "status": "blocked", "reason": "Independent live fault verifier missing"})
            continue
        if item is None:
            faults.append({"scenario": name, "status": "blocked", "reason": "No selected live receipt"})
            continue
        path = Path(state_dir) / f"candidate-queue-{item['campaign_id']}.json"
        try:
            if path.is_symlink() or not path.is_file():
                raise ValueError("Retained campaign receipt unavailable")
            campaign = json.loads(path.read_text())
            if campaign.get("campaign_id") != item["campaign_id"]:
                raise ValueError("Retained campaign identity mismatch")
            if name in ("two-slot-capacity-fairness", "guest-freshness-isolation"):
                found = [[r for r in campaign.get("receipts", []) if r.get("resource_id") == identity]
                         for identity in item["resource_ids"]]
                if any(len(matches) != 1 for matches in found):
                    raise ValueError("Selected paired resource is ambiguous or absent")
                if name == "two-slot-capacity-fairness":
                    result = review_fairness(
                        plan, campaign, (found[0][0], found[1][0], found[2][0]),
                        item["selection_event_id"], cfg, state_dir,
                    )
                    eligible = "eligible_fairness_evidence"
                    expected_count = 3
                else:
                    result = review_isolation(
                        plan, campaign, (found[0][0], found[1][0]), cfg, state_dir,
                    )
                    eligible = "eligible_isolation_evidence"
                    expected_count = 2
                if result["status"] == eligible:
                    identities = [
                        (row["repository"], row["run_id"], row["run_attempt"], row["job_id"])
                        for row in result["jobs"]
                    ]
                    if len(identities) != expected_count or len(set(identities)) != expected_count or any(
                        identity in used_jobs for identity in identities
                    ):
                        raise ValueError("Live GitHub job reused for another acceptance cell")
                    used_jobs.update(identities)
                    result["status"] = "eligible_fault_evidence"
                    result["scenario"] = name
            elif name == "incompatible-architecture-exclusion":
                matches = [r for r in campaign.get("receipts", []) if r.get("resource_id") == item["resource_id"]]
                if len(matches) != 1:
                    raise ValueError("Selected architecture resource is ambiguous or absent")
                result = review_architecture_exclusion(
                    plan, campaign, matches[0], item["selection_event_id"],
                    item["negative_repository"], item["negative_run_id"],
                    item["negative_attempt"], item["negative_job_id"], cfg, state_dir,
                    read_run=read_run, read_jobs=read_jobs, read_log=read_log,
                )
                if result["status"] == "eligible_architecture_exclusion_evidence":
                    identities = [
                        (row["repository"], row["run_id"], row["run_attempt"], row["job_id"])
                        for row in (result["positive_job"], result["negative_job"])
                    ]
                    if len(set(identities)) != 2 or any(identity in used_jobs for identity in identities):
                        raise ValueError("Live GitHub job reused for another acceptance cell")
                    used_jobs.update(identities)
                    result["status"] = "eligible_fault_evidence"
            elif name in ("cancellation", "guest-loss"):
                matches = [r for r in campaign.get("receipts", []) if r.get("resource_id") == item["resource_id"]]
                if len(matches) != 1:
                    raise ValueError("Selected fault resource is ambiguous or absent")
                review_fault = review_cancellation if name == "cancellation" else review_guest_loss
                result = review_fault(
                    plan, campaign, matches[0], cfg, state_dir,
                    read_run=read_run, read_jobs=read_jobs,
                )
                if result["status"] == ("eligible_cancellation_evidence" if name == "cancellation"
                                        else "eligible_guest_loss_evidence"):
                    result["status"] = "eligible_fault_evidence"
            elif name == "manager-restart-during-work":
                matches = [r for r in campaign.get("receipts", []) if r.get("resource_id") == item["resource_id"]]
                if len(matches) != 1:
                    raise ValueError("Selected restart resource is ambiguous or absent")
                result = review_restart_work(
                    plan, campaign, matches[0], item["before_log"], item["after_log"],
                    cfg, state_dir, read_run=read_run, read_jobs=read_jobs,
                    read_log=read_log,
                )
                if result["status"] == "eligible_restart_work_evidence":
                    result["status"] = "eligible_fault_evidence"
            elif name == "manager-restart-during-cleanup":
                matches = [r for r in campaign.get("receipts", []) if r.get("resource_id") == item["resource_id"]]
                if len(matches) != 1:
                    raise ValueError("Selected cleanup restart resource is ambiguous or absent")
                result = review_restart_cleanup(
                    plan, campaign, matches[0], item["before_log"], item["after_log"],
                    cfg, state_dir, read_run=read_run, read_jobs=read_jobs,
                    read_log=read_log,
                )
                if result["status"] == "eligible_restart_cleanup_evidence":
                    result["status"] = "eligible_fault_evidence"
            elif name == "drain-resume":
                found = [[r for r in campaign.get("receipts", []) if r.get("resource_id") == identity]
                         for identity in item["resource_ids"]]
                if any(len(matches) != 1 for matches in found):
                    raise ValueError("Selected drain resource is ambiguous or absent")
                result = review_drain_resume(
                    plan, campaign, found[0][0], found[1][0],
                    item["pause_event_id"], item["queue_event_id"],
                    item["resume_event_id"], cfg, state_dir,
                    read_run=read_run, read_jobs=read_jobs, read_log=read_log,
                )
                if result["status"] == "eligible_drain_resume_evidence":
                    identities = [(row["repository"], row["run_id"], row["run_attempt"], row["job_id"])
                                  for row in result["jobs"]]
                    if len(identities) != 2 or len(set(identities)) != 2 or any(
                        identity in used_jobs for identity in identities
                    ):
                        raise ValueError("Live GitHub job reused for another acceptance cell")
                    used_jobs.update(identities)
                    result["status"] = "eligible_fault_evidence"
            elif name == "deliberate-failure-fix":
                fixed = [r for r in campaign.get("receipts", []) if r.get("resource_id") == item["resource_id"]]
                failure_path = Path(state_dir) / f"candidate-queue-{item['failure_campaign_id']}.json"
                if (len(fixed) != 1 or failure_path.is_symlink() or not failure_path.is_file()):
                    raise ValueError("Failure/fix campaign receipt unavailable")
                failed_campaign = json.loads(failure_path.read_text())
                failed = [r for r in failed_campaign.get("receipts", [])
                          if r.get("resource_id") == item["failure_resource_id"]]
                if len(failed) != 1:
                    raise ValueError("Selected deliberate failure resource unavailable")
                result = review_failure_fix(
                    plan, item["manifest"], item["arm_event_id"],
                    failed_campaign, failed[0], campaign, fixed[0], cfg, state_dir,
                    read_run=read_run, read_jobs=read_jobs, read_log=read_log,
                )
                if result["status"] == "eligible_failure_fix_evidence":
                    identities = [(row["repository"], row["run_id"], row["run_attempt"], row["job_id"])
                                  for row in result["jobs"]]
                    if len(identities) != 2 or len(set(identities)) != 2 or any(
                        identity in used_jobs for identity in identities
                    ):
                        raise ValueError("Live GitHub job reused for another acceptance cell")
                    used_jobs.update(identities)
                    result["status"] = "eligible_fault_evidence"
            else:
                matches = [r for r in campaign.get("receipts", []) if r.get("resource_id") == item["resource_id"]]
                if len(matches) != 1:
                    raise ValueError("Selected resource receipt is ambiguous or absent")
                result = review_registration_cleanup(
                    plan, campaign, matches[0], cfg, state_dir,
                    read_run=read_run, read_jobs=read_jobs, read_log=read_log,
                )
            result["scenario"] = name
            if name in ("registration-cleanup", "cancellation", "guest-loss",
                        "manager-restart-during-work", "manager-restart-during-cleanup") and result["status"] == "eligible_fault_evidence":
                identity = (result["repository"], result["run_id"], result["run_attempt"], result["job_id"])
                if identity in used_jobs:
                    raise ValueError("Live GitHub job reused for another acceptance cell")
                used_jobs.add(identity)
            faults.append(result)
        except (AttributeError, OSError, ValueError, TypeError, KeyError) as error:
            faults.append({"scenario": name, "status": "blocked", "reason": str(error) if isinstance(error, ValueError) else type(error).__name__})
    return {
        "status": "blocked",
        "qualification": "not_claimed",
        "image_sha256": plan["image_sha256"],
        "plan_id": plan_id(plan),
        "workload_status": "eligible" if all(r["status"] == "eligible_workload_evidence" for r in rows) else "blocked",
        "fault_status": "eligible" if all(r["status"] == "eligible_fault_evidence" for r in faults) else "blocked",
        "workloads": rows,
        "faults": faults,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        report = review_selection(json.loads(args.plan.read_text()), json.loads(args.selection.read_text()), config(), args.state_dir)
    except (OSError, ValueError, TypeError, KeyError) as error:
        report = {"status": "blocked", "qualification": "not_claimed", "reason": type(error).__name__}
    print(json.dumps(report, sort_keys=True))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
