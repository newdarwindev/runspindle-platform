"""Queue-scoped candidate evidence collection; image acceptance remains blocked.

The opt-in campaign can register disposable runners through the existing bounded
candidate backend. Its observations never self-certify image qualification.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from . import model as _model
from .backend import ROOT, digest, image_binding
from .candidate import protected_images, run_campaign, verify_executor
from .candidate import validate_plan as validate_observation_plan

FAULT_SCENARIOS = (
    "deliberate-failure-fix",
    "two-slot-capacity-fairness",
    "guest-freshness-isolation",
    "registration-cleanup",
    "cancellation",
    "guest-loss",
    "manager-restart-during-work",
    "manager-restart-during-cleanup",
    "drain-resume",
    "incompatible-architecture-exclusion",
)

QUALIFICATION_FIELDS = frozenset(
    {
        "purpose",
        "assignment_scope",
        "qualification_scenarios",
        "qualified_pair_sha256",
        "image_manifest_sha256",
        "workload_revisions",
    }
)
PROTECTED_IMAGES = (
    "qualified.qcow2",
    "qualified.json",
    "qualified.previous.qcow2",
    "qualified.previous.json",
)


def required_scenarios(cfg: dict[str, Any]) -> list[str]:
    owner = cfg["owner"]
    return [
        "platform-ci-push",
        *(f"repository-validation:{owner}/{repo}" for repo in cfg["repositories"]),
        *FAULT_SCENARIOS,
    ]


def validate_qualification_plan(
    plan: dict[str, Any], cfg: dict[str, Any]
) -> dict[str, Any]:
    """Reject observation plans and incomplete acceptance scopes before effects."""
    if not isinstance(plan, dict) or set(plan) != set(OBSERVATION_FIELDS) | QUALIFICATION_FIELDS:
        raise ValueError("Distinct queue qualification plan required")
    observation = {key: plan[key] for key in OBSERVATION_FIELDS}
    validate_observation_plan(observation, cfg)
    if plan["purpose"] != "strix-candidate-image-qualification-v1":
        raise ValueError("Wrong qualification purpose")
    if plan["assignment_scope"] != "repository-queue-not-exact-run":
        raise ValueError("Repository-wide assignment acknowledgment required")
    if plan["qualification_scenarios"] != required_scenarios(cfg):
        raise ValueError("Complete ordered live acceptance matrix required")
    revisions = plan["workload_revisions"]
    if not isinstance(revisions, dict) or set(revisions) != set(plan["repositories"]):
        raise ValueError("Exact revisions for every configured repository required")
    for repository in plan["repositories"]:
        target = revisions[repository]
        ref = "ci/strix-push-validation" if repository.endswith("/runspindle-platform") else "main"
        workflow = (
            ".github/workflows/candidate-fleet-qualification.yml"
            if repository.endswith(("/technical-explainer-video", "/runspindle-tether"))
            else ".github/workflows/fleet-qualification.yml"
        )
        if (
            not isinstance(target, dict)
            or set(target) != {"ref", "sha", "workflow_path"}
            or target["ref"] != ref
            or target["workflow_path"] != workflow
            or not isinstance(target["sha"], str)
            or not re.fullmatch(r"[0-9a-f]{40}", target["sha"])
        ):
            raise ValueError("Invalid exact workload revision")
    pins = plan["qualified_pair_sha256"]
    if not isinstance(pins, dict) or set(pins) != set(PROTECTED_IMAGES):
        raise ValueError("Complete qualified and rollback pair pins required")
    for value in pins.values():
        if not isinstance(value, str) or len(value) != 64 or any(
            char not in "0123456789abcdef" for char in value
        ):
            raise ValueError("Invalid qualified or rollback pair digest")
    value = plan["image_manifest_sha256"]
    if not isinstance(value, str) or len(value) != 64 or any(
        char not in "0123456789abcdef" for char in value
    ):
        raise ValueError("Invalid exact candidate manifest digest")
    return plan


def verify_qualified_candidate(plan: dict[str, Any], state_dir: str | Path) -> None:
    """Read sealed image and its source-named manifest, never shared candidate.json."""
    image = Path(plan["image_path"])
    manifest = Path(state_dir) / ("candidate-" + plan["image_source_sha"] + ".json")
    if image.is_symlink() or not image.is_file() or manifest.is_symlink() or not manifest.is_file():
        raise ValueError("Candidate image or exact manifest unavailable")
    image_stat = image.stat()
    if image_stat.st_uid != 0 or image_stat.st_mode & 0o222:
        raise ValueError("Candidate image must be root-owned and read-only")
    if digest(manifest) != plan["image_manifest_sha256"]:
        raise ValueError("Exact candidate manifest changed")
    if digest(image) != plan["image_sha256"]:
        raise ValueError("Exact candidate image changed")
    bound = image_binding(image, manifest, plan["image_sha256"], candidate=True)
    for key in (
        "image_source_sha",
        "controller_sha256",
        "recipe_sha256",
        "tool_closure_sha256",
    ):
        if bound[key] != plan[key]:
            raise ValueError("Exact candidate binding changed")


def inspect_qualification_plan(
    plan: dict[str, Any], cfg: dict[str, Any], state_dir: str | Path
) -> dict[str, Any]:
    """Read exact bytes and bindings, but never report image acceptance."""
    validate_qualification_plan(plan, cfg)
    verify_qualified_candidate(plan, state_dir)
    executor = verify_executor(plan)
    if protected_images() != plan["qualified_pair_sha256"]:
        raise ValueError("Qualified or rollback pair changed")
    return {
        "status": "plan_inspected",
        "qualification": "blocked_pending_live_acceptance",
        "assignment_scope": plan["assignment_scope"],
        "image_sha256": plan["image_sha256"],
        "execution_controller": executor,
        "required_scenarios": required_scenarios(cfg),
    }


def execute_qualification_campaign(
    plan: dict[str, Any],
    cfg: dict[str, Any],
    state_dir: str | Path,
    *,
    acknowledge_repository_queue: bool,
    acknowledge_qualification_scope: bool,
    cleanup_hold_seconds: int = 0,
    acknowledge_cleanup_fault_interruption: bool = False,
    single_reservation_trial: bool = False,
    acknowledge_single_reservation_trial: bool = False,
) -> dict[str, Any]:
    """Collect bounded live observations; never self-certify acceptance."""
    if acknowledge_repository_queue is not True or acknowledge_qualification_scope is not True:
        raise ValueError("Both queue and qualification scope acknowledgments required")
    if (type(cleanup_hold_seconds) is not int or not 0 <= cleanup_hold_seconds <= 90
            or (cleanup_hold_seconds > 0 and acknowledge_cleanup_fault_interruption is not True)
            or (cleanup_hold_seconds == 0 and acknowledge_cleanup_fault_interruption is True)):
        raise ValueError("Separate bounded cleanup fault acknowledgment required")
    if (type(single_reservation_trial) is not bool
            or type(acknowledge_single_reservation_trial) is not bool
            or single_reservation_trial is not acknowledge_single_reservation_trial
            or (single_reservation_trial and cleanup_hold_seconds)):
        raise ValueError("Separate single-reservation trial acknowledgment required")
    inspect_qualification_plan(plan, cfg, state_dir)
    # Import locally to avoid a module cycle: source preflight uses this plan
    # validator, while the opt-in execution path must enforce the source gate.
    from .queue_workflow_preflight import inspect_remote_workflows

    source = inspect_remote_workflows(plan, cfg)
    if source["status"] != "source_preflight_passed":
        raise ValueError("Exact remote qualification workflow preflight blocked")
    observation_plan = {key: plan[key] for key in OBSERVATION_FIELDS}
    raw = run_campaign(
        observation_plan, state_dir, True,
        cleanup_hold_seconds=cleanup_hold_seconds,
        max_reservations=1 if single_reservation_trial else None,
    )
    inspect_qualification_plan(plan, cfg, state_dir)
    return {
        "status": "blocked",
        "qualification": "blocked_pending_live_acceptance",
        "evidence_class": "bounded_candidate_queue_observation",
        "observation_status": raw["status"],
        "observation_campaign_id": raw["campaign_id"],
        "assignment_scope": plan["assignment_scope"],
        "image_sha256": plan["image_sha256"],
        "required_scenarios": required_scenarios(cfg),
    }


# Mirror the field names but delegate all observation value checks to its
# validator. If that schema changes, this one fails closed until reviewed.
OBSERVATION_FIELDS = frozenset(
    {
        "repositories",
        "acknowledge_repository_queue",
        "admission_seconds",
        "cleanup_seconds",
        "image_path",
        "image_sha256",
        "image_source_sha",
        "controller_sha256",
        "recipe_sha256",
        "tool_closure_sha256",
        "execution_source_sha",
        "execution_controller_sha256",
    }
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument(
        "--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet"
    )
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--acknowledge-repository-queue", action="store_true")
    parser.add_argument("--acknowledge-qualification-scope", action="store_true")
    parser.add_argument("--hold-after-guest-destroy-seconds", type=int, default=0)
    parser.add_argument("--acknowledge-cleanup-fault-interruption", action="store_true")
    parser.add_argument("--single-reservation-trial", action="store_true")
    parser.add_argument("--acknowledge-single-reservation-trial", action="store_true")
    args = parser.parse_args()
    try:
        plan = json.loads(args.plan.read_text())
        cfg = _model.config()
        if (args.hold_after_guest_destroy_seconds or args.acknowledge_cleanup_fault_interruption) and not args.execute:
            raise ValueError("Cleanup fault hold requires separate live execution")
        if (args.single_reservation_trial or args.acknowledge_single_reservation_trial) and not args.execute:
            raise ValueError("Single-reservation trial requires separate live execution")
        if args.execute:
            validate_qualification_plan(plan, cfg)
            if not args.acknowledge_repository_queue or not args.acknowledge_qualification_scope:
                raise ValueError("Both scope acknowledgments required")
            print(
                "WARNING: THIS CAMPAIGN REGISTERS EPHEMERAL RUNNERS THAT CAN "
                "CLAIM ANY MATCHING QUEUED JOB IN THE CONFIGURED REPOSITORIES. "
                "THE JOB MAY DIFFER FROM A PLANNED ACCEPTANCE SCENARIO. "
                "A PASSING QUEUE OBSERVATION DOES NOT QUALIFY THE IMAGE. "
                "THE NORMAL FLEET REMAINS STOPPED AND DRAINED AFTER CLEANUP.",
                file=sys.stderr,
            )
            report = execute_qualification_campaign(
                plan,
                cfg,
                args.state_dir,
                acknowledge_repository_queue=True,
                acknowledge_qualification_scope=True,
                cleanup_hold_seconds=args.hold_after_guest_destroy_seconds,
                acknowledge_cleanup_fault_interruption=args.acknowledge_cleanup_fault_interruption,
                single_reservation_trial=args.single_reservation_trial,
                acknowledge_single_reservation_trial=args.acknowledge_single_reservation_trial,
            )
        else:
            report = inspect_qualification_plan(plan, cfg, args.state_dir)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
        report = {"status": "blocked", "reason": type(error).__name__}
    print(json.dumps(report, sort_keys=True))
    return 2  # Inspection never qualifies the image.


if __name__ == "__main__":
    raise SystemExit(main())
