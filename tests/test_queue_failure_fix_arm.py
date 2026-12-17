"""Synthetic pretrial failure/fix manifest arming; no GitHub or runners."""

import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable, TypedDict

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.queue_failure_fix_arm import arm_failure_fix, validate_manifest
from tools.runner_fleet.state import State


def manifest() -> dict[str, Any]:
    return {
        "repository": "newdarwindev/runspindle-core",
        "ref": "ci/strix-failure-fix-trial",
        "workflow_path": ".github/workflows/fleet-qualification.yml",
        "failure_sha": "a" * 40,
        "fix_sha": "b" * 40,
        "marker": "RUNSPINDLE_FAULT_EXACT_TRIAL_01",
        "step_name": "Run implemented validation",
        "changed_file": "tests/fault_trial.py",
        "patch_sha256": "c" * 64,
    }


class ArmCallbacks(TypedDict):
    inspect_plan: Callable[..., dict[str, Any]]
    inspect_source: Callable[..., dict[str, Any]]
    service_state: Callable[..., str]


class FailureFixArmTests(unittest.TestCase):
    def test_manifest_rejects_unplanned_source_and_same_revision(self) -> None:
        p = qualification_plan()
        validate_manifest(manifest(), p)
        for change in (
            {"repository": "foreign/repo"},
            {"ref": "main"},
            {"ref": "ci/../escape"},
            {"fix_sha": "a" * 40},
            {"marker": "generic"},
            {"changed_file": "../outside"},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_manifest(manifest() | change, p)

    def test_arm_requires_ack_and_records_unique_pretrial_event(self) -> None:
        p, m = qualification_plan(), manifest()
        with tempfile.TemporaryDirectory() as directory:
            state = State(directory)
            self.addCleanup(state.db.close)
            state.set("drained", True)
            for name in ("manager.lock", "direct-admission.lock"):
                Path(directory, name).touch()
            checks: ArmCallbacks = {
                "inspect_plan": lambda *_: {
                    "status": "plan_inspected",
                    "image_sha256": p["image_sha256"],
                },
                "inspect_source": lambda *_: {"status": "source_preflight_passed"},
                "service_state": lambda *_, **__: "inactive",
            }
            read = arm_failure_fix(p, m, directory, execute=False, **checks)
            self.assertEqual(read["execution"], "not_run")
            self.assertEqual(
                state.db.execute(
                    "SELECT count(*) FROM events WHERE kind='candidate_failure_fix_armed'"
                ).fetchone()[0],
                0,
            )
            with self.assertRaisesRegex(ValueError, "acknowledgment"):
                arm_failure_fix(p, m, directory, execute=True, **checks)
            armed = arm_failure_fix(
                p, m, directory, execute=True, acknowledge=True, **checks
            )
            self.assertEqual(armed["status"], "failure_fix_armed")
            self.assertEqual(
                state.db.execute(
                    "SELECT count(*) FROM events WHERE kind='candidate_failure_fix_armed'"
                ).fetchone()[0],
                1,
            )
            with self.assertRaisesRegex(RuntimeError, "already armed"):
                arm_failure_fix(
                    p, m, directory, execute=True, acknowledge=True, **checks
                )


if __name__ == "__main__":
    unittest.main()
