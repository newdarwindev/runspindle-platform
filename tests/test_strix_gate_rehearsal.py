"""Offline classification of invented validation receipts; no runner API."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import cast

SCRIPT = Path(__file__).resolve()
FIXTURE = SCRIPT.with_name("fixtures") / "strix-gate-rehearsal.json"
CLEANUP = ("slot", "process", "registration")
OUTCOMES = {
    "passed": "verified_fixture",
    "queued-unassigned": "queued_unassigned",
    "wrong-label": "wrong_runner_label",
    "stale-revision": "stale_revision",
    "incomplete-cleanup": "incomplete_cleanup",
    "missing-check": "required_check_not_passed",
    "wrong-job": "wrong_job",
    "wrong-attempt": "wrong_attempt",
    "wrong-architecture": "wrong_architecture",
    "wrong-image": "wrong_image",
    "unapproved-repository": "unapproved_repository",
    "unapproved-event": "unapproved_event",
    "missing-receipt": "missing_receipt",
    "quota-deferred": "deferred_quota",
    "capacity-deferred": "deferred_capacity",
    "invalid-deferral": "inconsistent_deferral",
    "cancelled-unassigned": "cancelled_unassigned",
    "cancelled-cleaned": "cancelled_assigned_cleanup_verified",
    "cancelled-cleanup-unverified": "cancelled_assigned_cleanup_unverified",
}


def _record(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError("expected a string-keyed fixture object")
    return cast(dict[str, object], value)


def classify(expected: dict[str, object], seen: dict[str, object]) -> str:
    bindings = {
        "repository": "unapproved_repository",
        "event": "unapproved_event",
        "run_id": "wrong_run",
        "job_id": "wrong_job",
        "attempt": "wrong_attempt",
        "revision": "stale_revision",
    }
    for field, mismatch in bindings.items():
        if seen.get(field) != expected[field]:
            return mismatch

    runner = seen.get("runner_id")
    assigned = isinstance(runner, str) and bool(runner)
    status = seen.get("job_status")
    conclusion = seen.get("job_conclusion")
    deferral = seen.get("deferral")
    if deferral in ("quota", "capacity"):
        if status == "queued" and not assigned and conclusion is None:
            return f"deferred_{deferral}"
        return "inconsistent_deferral"
    if not assigned:
        if status == "completed" and conclusion == "cancelled":
            return "cancelled_unassigned"
        return "queued_unassigned" if status == "queued" else "unassigned"

    for field, mismatch in (
        ("runner_label", "wrong_runner_label"),
        ("architecture", "wrong_architecture"),
        ("image", "wrong_image"),
    ):
        if seen.get(field) != expected[field]:
            return mismatch
    if status != "completed":
        return "job_not_complete"
    cleanup = _record(seen.get("cleanup", {}))
    cleaned = all(cleanup.get(name) is True for name in CLEANUP)
    if conclusion == "cancelled":
        if cleaned:
            return "cancelled_assigned_cleanup_verified"
        return "cancelled_assigned_cleanup_unverified"
    if conclusion != "success":
        return "job_not_passed"
    if seen.get("receipt_present") is not True:
        return "missing_receipt"

    required = expected["checks"]
    if (
        not isinstance(required, list)
        or not required
        or not all(isinstance(name, str) for name in required)
    ):
        raise ValueError("fixture must name required checks")
    checks = _record(seen.get("checks", {}))
    if any(checks.get(name) != "success" for name in required):
        return "required_check_not_passed"
    if not cleaned:
        return "incomplete_cleanup"
    return "verified_fixture"


def replay(scenario: str) -> dict[str, object]:
    fixture = _record(json.loads(FIXTURE.read_text(encoding="utf-8")))
    expected = _record(fixture["expected"])
    observed = _record(fixture["good"]) | _record(_record(fixture["cases"])[scenario])
    outcome = classify(expected, observed)
    return {
        "synthetic_only": True,
        "live_ci_verified": False,
        "scenario": scenario,
        "outcome": outcome,
        "fixture_gate_verified": outcome == "verified_fixture",
        "passed": outcome == OUTCOMES[scenario],
    }


class StrixGateRehearsalTests(unittest.TestCase):
    def test_all_cases_via_cli_have_stable_receipts(self) -> None:
        for scenario, expected in OUTCOMES.items():
            with self.subTest(scenario=scenario):
                cmd = [sys.executable, str(SCRIPT), scenario]
                output = subprocess.check_output(cmd, text=True)
                self.assertEqual(output, subprocess.check_output(cmd, text=True))
                self.assertEqual(
                    json.loads(output),
                    {
                        "synthetic_only": True,
                        "live_ci_verified": False,
                        "scenario": scenario,
                        "outcome": expected,
                        "fixture_gate_verified": scenario == "passed",
                        "passed": True,
                    },
                )

    def test_truthy_cleanup_cannot_substitute_for_confirmed_cleanup(self) -> None:
        fixture = _record(json.loads(FIXTURE.read_text(encoding="utf-8")))
        expected = _record(fixture["expected"])
        good = _record(fixture["good"])
        observed = good | {
            "cleanup": {"slot": True, "process": True, "registration": 1}
        }
        self.assertEqual(classify(expected, observed), "incomplete_cleanup")

    def test_queued_assignment_does_not_credit_passed_checks(self) -> None:
        fixture = _record(json.loads(FIXTURE.read_text(encoding="utf-8")))
        expected = _record(fixture["expected"])
        good = _record(fixture["good"])
        self.assertEqual(
            classify(expected, good | {"job_status": "queued"}), "job_not_complete"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=OUTCOMES)
    receipt = replay(parser.parse_args().scenario)
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
