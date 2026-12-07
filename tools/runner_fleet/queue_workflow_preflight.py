"""Read-only GitHub source preflight for a queue qualification plan.

This checks that planned workflows exist on their exact remote revisions. It
does not dispatch jobs, authorize repository-wide assignment, or qualify an
image. Review the validation commands and conditional expressions separately.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
from pathlib import Path
from typing import Any, Callable

import yaml

from .manager import gh
from .model import config
from .queue_qualification import validate_qualification_plan

LABELS = ["self-hosted", "linux", "x64", "runspindle-isolated", "strix"]
PLATFORM_PUSH_WORKFLOW = ".github/workflows/validation.yml"
CHECKOUT = "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"


def _source(data: dict[str, Any]) -> str:
    if data.get("type") != "file" or data.get("encoding") != "base64":
        raise ValueError("Workflow source is not a GitHub file")
    return base64.b64decode("".join(data["content"].split()), validate=True).decode("utf-8")


def _workflow(source: str, *, push: bool) -> None:
    # BaseLoader preserves the literal `on` key that YAML 1.1 treats as bool.
    data = yaml.load(source, Loader=yaml.BaseLoader)
    if not isinstance(data, dict) or not isinstance(data.get("on"), dict):
        raise ValueError("Workflow triggers unavailable")
    if ("push" if push else "workflow_dispatch") not in data["on"]:
        raise ValueError("Required workflow trigger missing")
    permissions = data.get("permissions")
    if not isinstance(permissions, dict) or permissions.get("contents") != "read":
        raise ValueError("Workflow contents permission changed")
    jobs = data.get("jobs")
    job = jobs.get("strix-linux-x64") if isinstance(jobs, dict) else None
    if not isinstance(job, dict) or job.get("runs-on") != LABELS:
        raise ValueError("Static isolated Strix lane missing")
    if job.get("name") != ("validation / strix-linux-x64" if push else "strix-linux-x64"):
        raise ValueError("Strix job name changed")
    timeout = job.get("timeout-minutes")
    if not isinstance(timeout, str) or not timeout.isdecimal() or not 1 <= int(timeout) <= 15:
        raise ValueError("Strix job timeout changed")
    steps = job.get("steps")
    if not isinstance(steps, list):
        raise ValueError("Strix steps unavailable")
    checkout = [step for step in steps if isinstance(step, dict) and str(step.get("uses", "")).startswith("actions/checkout@")]
    if not checkout or any(
        step.get("uses") != CHECKOUT
        or not isinstance(step.get("with"), dict)
        or step["with"].get("persist-credentials") != "false"
        for step in checkout
    ):
        raise ValueError("Pinned credential-free checkout missing")
    validation = [step for step in steps if isinstance(step, dict) and step.get("name") == "Run implemented validation"]
    if len(validation) != 1 or not isinstance(validation[0].get("run"), str) or not validation[0]["run"].strip():
        raise ValueError("Implemented validation step missing")


def inspect_remote_workflows(
    plan: dict[str, Any], cfg: dict[str, Any],
    *, read: Callable[[str], dict[str, Any]] = gh,
) -> dict[str, Any]:
    """Return per-repository gates; any mismatch blocks the entire preflight."""
    validate_qualification_plan(plan, cfg)
    checks = []
    for repository in plan["repositories"]:
        target = plan["workload_revisions"][repository]
        item: dict[str, Any] = {"repository": repository, "ref": target["ref"], "sha": target["sha"]}
        try:
            head = read(f"repos/{repository}/git/ref/heads/{target['ref']}")
            if head.get("object", {}).get("sha") != target["sha"]:
                raise ValueError("Reviewed SHA is not the current remote ref")
            paths = [target["workflow_path"]]
            if repository.endswith("/runspindle-platform"):
                paths.append(PLATFORM_PUSH_WORKFLOW)
            for path in paths:
                file = read(f"repos/{repository}/contents/{path}?ref={target['sha']}")
                _workflow(_source(file), push=path == PLATFORM_PUSH_WORKFLOW)
            item["status"] = "source_preflight_passed"
            item["workflow_paths"] = paths
        except (AttributeError, binascii.Error, KeyError, TypeError, ValueError, RuntimeError, UnicodeError, yaml.YAMLError) as error:
            item["status"] = "blocked"
            item["reason"] = str(error) if isinstance(error, ValueError) else type(error).__name__
        checks.append(item)
    return {
        "status": "source_preflight_passed" if all(item["status"] == "source_preflight_passed" for item in checks) else "blocked",
        "qualification": "not_claimed",
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = inspect_remote_workflows(json.loads(args.plan.read_text()), config())
    except (OSError, ValueError, TypeError, KeyError) as error:
        report = {"status": "blocked", "qualification": "not_claimed", "reason": type(error).__name__}
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "source_preflight_passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
