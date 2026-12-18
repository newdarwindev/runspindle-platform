"""Render one bounded, read-only Strix queue observation for operators."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, NoReturn

SCHEMA_VERSION = 1
MAX_INPUT_BYTES = 1_048_576
MAX_ROWS = 500
MAX_SLOTS = 4
DEFAULT_MAX_AGE = 60
MAX_AGE_LIMIT = 300

REPOSITORY = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}"
)
SHA = re.compile(r"[0-9a-f]{40}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _./():-]{0,79}")
UTC_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
SLOT_STATES = {"active", "free", "quarantined"}
GITHUB_STATES = {
    "queued",
    "pending",
    "waiting",
    "requested",
    "in_progress",
    "completed",
}
TEARDOWN_STATES = {"pending", "verified", "unknown", "not_applicable"}
DEPENDENCIES = {"ready", "waiting", "invalid", "unknown"}
ROUTES = {"matched", "unmatched", "unknown"}
ADMISSION = {"eligible", "held", "unknown"}
CONCLUSIONS = {
    "success",
    "failure",
    "cancelled",
    "skipped",
    "neutral",
    "timed_out",
    "action_required",
    "stale",
    "startup_failure",
}
ROW_STATES = (
    "runnable",
    "waiting_dependencies",
    "capacity_wait",
    "unmatched_route",
    "explicit_hold",
    "obsolete_tail",
    "running",
    "ended_waiting_teardown",
    "passed",
    "workload_failed",
    "unknown",
)


class SnapshotError(ValueError):
    """Invalid input without echoing any untrusted value."""


def object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise SnapshotError("duplicate JSON key")
        result[key] = value
    return result


def invalid_number(_value: str) -> NoReturn:
    raise SnapshotError("invalid JSON number")


def utc_time(value: object) -> datetime:
    if not isinstance(value, str) or not UTC_TIME.fullmatch(value):
        raise SnapshotError("invalid UTC timestamp")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def utc_string(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def enum(value: Any, choices: set[str], label: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise SnapshotError("invalid " + label)
    return value


def integer(value: Any, minimum: int, maximum: int, label: str) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise SnapshotError("invalid " + label)
    return value


def sanitized(value: Any, pattern: re.Pattern[str], label: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise SnapshotError("invalid " + label)
    return value


def slot_inventory(value: Any) -> dict[int, str]:
    if not isinstance(value, list) or len(value) != MAX_SLOTS:
        raise SnapshotError("invalid slot inventory")
    slots: dict[int, str] = {}
    for row in value:
        if not isinstance(row, dict):
            raise SnapshotError("invalid slot")
        index = integer(row.get("id"), 0, MAX_SLOTS - 1, "slot id")
        if index in slots:
            raise SnapshotError("duplicate slot id")
        slots[index] = enum(row.get("state"), SLOT_STATES, "slot state")
    return slots


def decision(
    row: dict[str, Any],
    state: str,
    conclusion: str | None,
    teardown: str,
    route: str,
    dependencies: str,
    admission: str,
    compatible_count: int | None,
) -> tuple[str, str]:
    if row.get("identity_verified") is not True:
        return "unknown", "identity_unverified"
    if state == "completed":
        if conclusion == "success":
            if teardown == "verified":
                return "passed", "job_and_teardown_verified"
            return "ended_waiting_teardown", "teardown_unverified"
        if conclusion == "failure" and row.get("workload_failure_verified") is True:
            return "workload_failed", "workload_failure"
        if conclusion in {"cancelled", "skipped"}:
            return "explicit_hold", "terminal_not_successful"
        return "unknown", "terminal_cause_unverified"
    if state == "in_progress":
        if row.get("execution_verified") is not True:
            return "unknown", "execution_unverified"
        kind = "aggregate_running" if row.get("aggregate") is True else "job_running"
        return "running", kind
    if row.get("execution_verified") is True or teardown == "verified":
        return "unknown", "queued_state_conflicts_with_execution"
    if row.get("aggregate") is True and dependencies == "invalid":
        return "obsolete_tail", "required_dependency_invalid"
    if route == "unmatched":
        return "unmatched_route", "no_signed_route"
    if route == "unknown":
        return "unknown", "route_unverified"
    if admission == "held":
        return "explicit_hold", "operator_or_policy_hold"
    if dependencies == "waiting":
        return "waiting_dependencies", "prerequisites_unfinished"
    if dependencies == "invalid":
        return "explicit_hold", "required_dependency_invalid"
    if dependencies == "unknown":
        return "unknown", "dependency_state_unverified"
    if state != "queued":
        return "explicit_hold", "provider_not_queued"
    if admission != "eligible":
        return "unknown", "admission_unverified"
    if compatible_count is None:
        return "unknown", "capacity_unverified"
    if compatible_count == 0:
        return "capacity_wait", "no_compatible_free_slot"
    return "runnable", "eligible_with_compatible_free_slot"


def render_row(
    row: Any, slots: dict[int, str], freshness: str
) -> tuple[tuple[str, int, int, int], dict[str, Any]]:
    if not isinstance(row, dict):
        raise SnapshotError("invalid job row")
    repo = sanitized(row.get("repository"), REPOSITORY, "repository")
    run = integer(row.get("run_id"), 1, 2**63 - 1, "run id")
    attempt = integer(row.get("attempt"), 1, 2**31 - 1, "attempt")
    job = integer(row.get("job_id"), 1, 2**63 - 1, "job id")
    name = sanitized(row.get("name"), NAME, "job name")
    head = sanitized(row.get("head_sha"), SHA, "head")
    workflow = integer(row.get("workflow_id"), 1, 2**63 - 1, "workflow id")
    state = enum(row.get("github_state"), GITHUB_STATES, "GitHub state")
    raw_conclusion = row.get("github_conclusion")
    conclusion = (
        None
        if raw_conclusion is None
        else enum(raw_conclusion, CONCLUSIONS, "conclusion")
    )
    if (state == "completed") != (conclusion is not None):
        raise SnapshotError("inconsistent GitHub result")
    teardown = enum(row.get("teardown", "unknown"), TEARDOWN_STATES, "teardown")
    route = enum(row.get("route", "unknown"), ROUTES, "route")
    dependencies = enum(
        row.get("dependencies", "unknown"), DEPENDENCIES, "dependencies"
    )
    admission = enum(row.get("admission", "unknown"), ADMISSION, "admission")
    reported_slots = row.get("compatible_free_slot_ids")
    if reported_slots is None:
        compatible = None
    else:
        if not isinstance(reported_slots, list) or len(reported_slots) > MAX_SLOTS:
            raise SnapshotError("invalid compatible slots")
        slot_ids = [
            integer(i, 0, MAX_SLOTS - 1, "compatible slot id") for i in reported_slots
        ]
        if len(set(slot_ids)) != len(slot_ids):
            raise SnapshotError("duplicate compatible slot")
        compatible = (
            len(slot_ids) if all(slots.get(i) == "free" for i in slot_ids) else None
        )
    if freshness != "fresh":
        disposition, reason = "unknown", "snapshot_" + freshness
        teardown = "unknown"
        compatible = None
    else:
        disposition, reason = decision(
            row, state, conclusion, teardown, route, dependencies, admission, compatible
        )
    return (repo, run, attempt, job), {
        "repository": repo,
        "run_id": run,
        "attempt": attempt,
        "job_id": job,
        "workflow_id": workflow,
        "head_sha": head,
        "name": name,
        "state": disposition,
        "reason": reason,
        "compatible_free_slots": compatible,
        "teardown": teardown,
        "evidence_url": f"https://github.com/{repo}/actions/runs/{run}/job/{job}",
    }


def snapshot(
    observation: Any, *, now: datetime, max_age_seconds: int = DEFAULT_MAX_AGE
) -> dict[str, Any]:
    """Accept an already normalized observation, never contact a live source."""
    if (
        not isinstance(observation, dict)
        or type(observation.get("schema_version")) is not int
        or observation["schema_version"] != SCHEMA_VERSION
    ):
        raise SnapshotError("unsupported input schema")
    max_age = integer(max_age_seconds, 1, MAX_AGE_LIMIT, "maximum age")
    observed = utc_time(observation.get("observed_at"))
    if now.tzinfo is None or now.utcoffset() is None:
        raise SnapshotError("sampling clock is not timezone-aware")
    now = now.astimezone(timezone.utc)
    age = (now - observed).total_seconds()
    if age < 0:
        freshness, reason = "unknown", "observation_from_future"
    elif age > max_age:
        freshness, reason = "stale", "observation_expired"
    elif observation.get("sources_complete") is not True:
        freshness, reason = "unknown", "input_sources_incomplete"
    else:
        freshness, reason = "fresh", "verified_observation"
    slots_raw = observation.get("slots")
    slots = slot_inventory(slots_raw) if slots_raw is not None else {}
    if freshness == "fresh" and not slots:
        freshness, reason = "unknown", "slot_inventory_missing"
    jobs = observation.get("jobs")
    if not isinstance(jobs, list) or len(jobs) > MAX_ROWS:
        raise SnapshotError("invalid job inventory size")
    rows_by_key: dict[tuple[str, int, int, int], dict[str, Any]] = {}
    unique_jobs: set[tuple[str, int]] = set()
    for row in jobs:
        key, result = render_row(row, slots, freshness)
        identity = (key[0], key[3])
        if identity in unique_jobs:
            raise SnapshotError("duplicate job identity")
        unique_jobs.add(identity)
        rows_by_key[key] = result
    counts = {name: 0 for name in ROW_STATES}
    rows = [rows_by_key[key] for key in sorted(rows_by_key)]
    for row in rows:
        counts[row["state"]] += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "observed_at": utc_string(observed),
        "generated_at": utc_string(now),
        "freshness": {"state": freshness, "reason": reason, "max_age_seconds": max_age},
        "slots": {
            "configured": MAX_SLOTS if slots else None,
            **{
                state: list(slots.values()).count(state)
                if freshness == "fresh"
                else None
                for state in sorted(SLOT_STATES)
            },
        },
        "runnable": counts["runnable"] if freshness == "fresh" else None,
        "rows": rows,
        "counts": counts,
    }


def load_observation(path: Path) -> Any:
    with path.open("rb") as source:
        data = source.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise SnapshotError("observation exceeds input bound")
    return json.loads(
        data, object_pairs_hook=object_pairs, parse_constant=invalid_number
    )


def atomic_export(path: Path, data: str) -> None:
    """Publish a private projection without touching any producer state."""
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stage:
            temporary = Path(stage.name)
            stage.write(data)
            stage.flush()
            os.fsync(stage.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observation", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--max-age-seconds", type=int, default=DEFAULT_MAX_AGE)
    args = parser.parse_args()
    try:
        if args.output and args.output.resolve() == args.observation.resolve():
            raise SnapshotError("input and output must differ")
        result = snapshot(
            load_observation(args.observation),
            now=datetime.now(timezone.utc),
            max_age_seconds=args.max_age_seconds,
        )
        data = json.dumps(result, separators=(",", ":")) + "\n"
        if args.output is None:
            sys.stdout.write(data)
        else:
            atomic_export(args.output, data)
    except SnapshotError as error:
        print(f"queue snapshot rejected: {error}", file=sys.stderr)
        return 2
    except (OSError, ValueError, RecursionError):
        print("queue snapshot unavailable: unreadable input or output", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
