"""Pure scheduling and evidence rules, independent of host virtualization."""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
REPOSITORIES = (
    "runspindle",
    "runspindle-core",
    "runspindle-host",
    "runspindle-browser",
    "runspindle-tether",
    "runspindle-refinery",
    "runspindle-console",
    "runspindle-platform",
    "homelike-kpi-conky",
    "langfuse-monitor",
    "technical-explainer-video",
)
SCENARIOS = (
    "repository_coverage",
    "native_mac_coverage",
    "real_workload",
    "isolation",
    "freshness",
    "capacity_fairness",
    "recovery",
    "host_availability",
    "truthful_failures",
)


def validate_config(
    value: dict[str, Any], *, candidate_policy: dict[str, Any] | None = None
) -> dict[str, Any]:
    # Existing fleet boundaries exchange dynamic JSON; candidate checks remain explicit.
    expected: tuple[str, ...] = REPOSITORIES
    if candidate_policy is not None:
        proposal = {
            "owner": "newdarwindev",
            "repositories": list(REPOSITORIES + ("runspindle-demo-suite",)),
            "activation_allowed": False,
        }
        if (
            candidate_policy != proposal
            or candidate_policy.get("activation_allowed") is not False
        ):
            raise ValueError("Fleet candidate policy changed")
        expected = REPOSITORIES + ("runspindle-demo-suite",)
    if value["owner"] != "newdarwindev" or tuple(value["repositories"]) != expected:
        raise ValueError("Fleet repository allowlist changed")
    return value


def config() -> dict[str, Any]:
    return validate_config(json.loads((ROOT / "fleet/config.json").read_text()))


def choose_jobs(
    cfg: dict[str, Any],
    host: str,
    queued: list[dict[str, Any]],
    active: list[dict[str, Any]],
    cursor: int = 0,
    drained: bool = False,
    *,
    candidate_video_workflow: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """One reservation per queued job, round-robin, capacity shared by lanes.

    Reservations include booting/unknown resources; callers must reconcile them
    before removing them. Existing persistent runners are never counted as ours.
    """
    # An offline candidate must never become an operational repository allowlist.
    validate_config(cfg)
    if type(candidate_video_workflow) is not bool:
        raise ValueError("Invalid candidate workflow policy")
    if drained:
        return [], cursor
    slots = max(0, cfg["hosts"][host]["capacity"] - len(active))
    # GitHub may still report a booting reservation as queued. Job IDs are
    # repository scoped; unidentifiable entries cannot reserve infrastructure.
    reserved = {(j.get("repository"), j.get("id")) for j in active if "id" in j}
    remaining = []
    seen = set(reserved)
    for job in queued:
        identity = (job.get("repository"), job.get("id"))
        if type(identity[1]) is not int or identity[1] <= 0 or identity in seen:
            continue
        seen.add(identity)
        remaining.append(job)
    selected = []
    repos = cfg["repositories"]
    while slots:
        for offset in range(len(repos)):
            index = (cursor + offset) % len(repos)
            repo = repos[index]
            match = next(
                (
                    j
                    for j in remaining
                    if j["repository"] == repo
                    and matching_lane(cfg, host, j["labels"]) is not None
                    and (host != "macbook" or admissible_mac_job(cfg, j))
                    and (
                        repo != "technical-explainer-video"
                        or admissible_video_job(host, j, candidate_video_workflow)
                    )
                ),
                None,
            )
            if match is not None:
                selected.append(match)
                remaining.remove(match)
                cursor = (index + 1) % len(repos)
                slots -= 1
                break
        else:
            break
    return selected, cursor


def admissible_video_job(
    host: str, job: dict[str, Any],
    candidate_workflow: bool = False,
) -> bool:
    """Only the public scaffold's trusted offline qualification can reserve Strix."""
    revision = job.get("head_sha")
    return (
        host == "strix"
        and job.get("head_repository") == "newdarwindev/technical-explainer-video"
        and job.get("event") == "workflow_dispatch"
        and job.get("head_branch") == "main"
        and job.get("workflow_path") in (
            (".github/workflows/fleet-qualification.yml", ".github/workflows/candidate-fleet-qualification.yml")
            if candidate_workflow is True else (".github/workflows/fleet-qualification.yml",)
        )
        and job.get("name") == "strix-linux-x64"
        and isinstance(revision, str)
        and re.fullmatch(r"[0-9a-f]{40}", revision) is not None
    )


def admissible_mac_job(cfg: dict[str, Any], job: dict[str, Any]) -> bool:
    """Require a repository, source revision and approved workflow binding.

    Labels alone are a routing request, not authority to start a guest.
    The future Mac manager must use this predicate on authoritative GitHub
    run/job data before reserving its single slot.
    """
    try:
        validate_config(cfg)
    except (KeyError, TypeError, ValueError):
        return False
    repo = job.get("repository")
    if repo not in cfg["repositories"]:
        return False
    lane = matching_lane(cfg, "macbook", job.get("labels"))
    if lane is None:
        return False
    if job.get("head_repository") != f"{cfg['owner']}/{repo}":
        return False
    if job.get("event") != "workflow_dispatch":
        return False
    branch = job.get("head_branch")
    if not isinstance(branch, str) or not (
        branch == "main" or branch.startswith("ci/")
    ):
        return False
    if not isinstance(job.get("head_sha"), str) or not re.fullmatch(
        r"[0-9a-f]{40}", job["head_sha"]
    ):
        return False
    path = job.get("workflow_path")
    names = {".github/workflows/fleet-qualification.yml": lane}
    return path in names and job.get("name") == names[path]


def matching_lane(cfg: dict[str, Any], host: str, labels: object) -> str | None:
    if not isinstance(labels, list) or not all(isinstance(x, str) for x in labels):
        return None
    requested = {label.lower() for label in labels}
    # An incomplete or augmented request must never be interpreted as a fleet
    # lane. In particular, generic Mac jobs lack an OS/architecture binding.
    if len(requested) != len(labels):
        return None
    lanes: dict[str, dict[str, Any]] = cfg["lanes"]
    for name, lane in lanes.items():
        if lane["host"] == host and requested == {x.lower() for x in lane["labels"]}:
            return name
    return None


def classify_job(job, sha, lane, runner_prefix="runspindle-fleet-"):
    """A green GitHub job alone does not qualify the requested lane or SHA."""
    if job.get("head_sha") != sha:
        return "blocked", "revision mismatch"
    if job.get("status") != "completed":
        return "blocked", "job not terminal"
    if not job.get("runner_name", "").startswith(runner_prefix):
        return "blocked", "runner is not fleet-owned"
    if not job.get("runner_id"):
        return "blocked", "runner identity missing"
    if not {x.lower() for x in lane["labels"]} <= {
        x.lower() for x in job.get("labels", [])
    }:
        return "blocked", "lane labels missing"
    if job.get("conclusion") != "success":
        return "failed", job.get("conclusion") or "missing conclusion"
    steps = job.get("steps", [])
    if not any(
        s.get("name") == "Run implemented validation"
        and s.get("conclusion") == "success"
        for s in steps
    ):
        return "blocked", "implemented workload evidence missing"
    return "passed", None


def empty_report(cfg, revisions):
    return {
        "schema_version": 1,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "evidence_class": "runner_qualification",
        "status": "blocked",
        "coverage": [
            {
                "repository": f"{cfg['owner']}/{repo}",
                "lane": lane,
                "requested_sha": revisions.get(repo),
                "status": "blocked",
                "reason": "not executed",
                "jobs": [],
            }
            for repo in cfg["repositories"]
            for lane in cfg["lanes"]
        ],
        "scenarios": {
            name: {"status": "blocked", "reason": "not exercised"} for name in SCENARIOS
        },
        "product_acceptance": "not_run",
    }
