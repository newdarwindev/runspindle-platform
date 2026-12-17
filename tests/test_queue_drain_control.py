"""Synthetic pause/resume control; no services, guests, or accounts are touched."""

import json
import os
import tempfile
import time
import unittest
from typing import Any, Callable, TypedDict

from tests.test_candidate_campaign import plan
from tools.runner_fleet.candidate import process_start_ticks
from tools.runner_fleet.queue_drain_control import _plan_digest, change_drain
from tools.runner_fleet.state import CandidateAdmissionPaused, State


class DrainCallbacks(TypedDict):
    inspect_plan: Callable[..., dict[str, Any]]
    inspect_source: Callable[..., dict[str, Any]]
    service_state: Callable[..., str]
    observe_slot: Callable[[int], dict[str, Any]]
    registrations: Callable[[str], list[dict[str, Any]]]


class DrainControlTests(unittest.TestCase):
    def test_pause_blocks_later_reservation_and_resume_requires_idle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state = State(directory)
            self.addCleanup(state.db.close)
            p = plan()
            campaign_id = "a" * 32
            state.set("drained", True)
            state.set(
                "candidate_campaign_checkpoint",
                {
                    "schema_version": 1,
                    "campaign_id": campaign_id,
                    "phase": "active",
                    "plan_sha256": _plan_digest(p),
                    "image_sha256": p["image_sha256"],
                    "execution_controller": {
                        "source_sha": p["execution_source_sha"],
                        "controller_sha256": p["execution_controller_sha256"],
                    },
                    "manager_pid": os.getpid(),
                    "manager_start_ticks": process_start_ticks(os.getpid()),
                    "admission_deadline_unix": time.time() + 100,
                },
            )
            state.set(
                "candidate_drain_control",
                {
                    "campaign_id": campaign_id,
                    "paused": False,
                },
            )
            kwargs: DrainCallbacks = {
                "inspect_plan": lambda *_: {
                    "status": "plan_inspected",
                    "image_sha256": p["image_sha256"],
                },
                "inspect_source": lambda *_: {"status": "source_preflight_passed"},
                "service_state": lambda *_, **__: "inactive",
                "observe_slot": lambda slot: {
                    "slot": slot,
                    "resource_id": None,
                    "ActiveState": "inactive",
                    "MainPID": "0",
                },
                "registrations": lambda _: [],
            }
            read = change_drain(p, directory, pause=True, execute=False, **kwargs)
            self.assertEqual(read["execution"], "not_run")
            self.assertFalse(state.get("candidate_drain_control")["paused"])
            with self.assertRaisesRegex(ValueError, "acknowledgment"):
                change_drain(p, directory, pause=True, execute=True, **kwargs)
            paused = change_drain(
                p, directory, pause=True, execute=True, acknowledge=True, **kwargs
            )
            self.assertEqual(paused["status"], "candidate_paused")
            with self.assertRaises(CandidateAdmissionPaused):
                state.reserve(
                    {"repository": "runspindle-platform", "id": 12},
                    candidate_campaign_id=campaign_id,
                )
            first = state.db.execute(
                "SELECT id,details FROM events WHERE kind='candidate_admission_paused'"
            ).fetchone()
            self.assertEqual(json.loads(first[1])["active_resources"], 0)
            self.assertEqual(
                state.get("candidate_drain_control")["transition_event_id"], first[0]
            )
            other = state.reserve({"repository": "runspindle-platform", "id": 13})
            with self.assertRaisesRegex(RuntimeError, "active candidate resources"):
                change_drain(
                    p, directory, pause=False, execute=True, acknowledge=True, **kwargs
                )
            state.update(other, "destroyed")
            resumed = change_drain(
                p, directory, pause=False, execute=True, acknowledge=True, **kwargs
            )
            self.assertEqual(resumed["status"], "candidate_resumed")
            second = state.db.execute(
                "SELECT id FROM events WHERE kind='candidate_admission_resumed'"
            ).fetchone()[0]
            self.assertLess(first[0], second)
            self.assertFalse(state.get("candidate_drain_control")["paused"])
            self.assertEqual(
                state.get("candidate_drain_control")["transition_event_id"], second
            )
            state.reserve(
                {"repository": "runspindle-platform", "id": 14},
                candidate_campaign_id=campaign_id,
            )

    def test_process_identity_must_match(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state = State(directory)
            self.addCleanup(state.db.close)
            p = plan()
            state.set("drained", True)
            state.set(
                "candidate_campaign_checkpoint",
                {
                    "schema_version": 1,
                    "campaign_id": "a" * 32,
                    "phase": "active",
                    "plan_sha256": _plan_digest(p),
                    "image_sha256": p["image_sha256"],
                    "execution_controller": {
                        "source_sha": p["execution_source_sha"],
                        "controller_sha256": p["execution_controller_sha256"],
                    },
                    "manager_pid": os.getpid(),
                    "manager_start_ticks": 1,
                    "admission_deadline_unix": time.time() + 100,
                },
            )
            state.set(
                "candidate_drain_control", {"campaign_id": "a" * 32, "paused": False}
            )
            with self.assertRaisesRegex(RuntimeError, "process changed"):
                change_drain(
                    p,
                    directory,
                    pause=True,
                    execute=False,
                    inspect_plan=lambda *_: {
                        "status": "plan_inspected",
                        "image_sha256": p["image_sha256"],
                    },
                    inspect_source=lambda *_: {"status": "source_preflight_passed"},
                    service_state=lambda *_, **__: "inactive",
                )


if __name__ == "__main__":
    unittest.main()
