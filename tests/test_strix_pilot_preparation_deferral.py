"""Exercise real private dispatcher entrypoints with synthetic in-memory doubles."""

from argparse import Namespace
from contextlib import ExitStack, contextmanager
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import strix_pilot as pilot
from tools.runner_fleet import backend, host_helper


class DispatcherPreparationTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.lock_depth = 0
        self.rows = [
            {
                "id": "b" * 32,
                "slot": 0,
                "repository": "runspindle-platform",
                "requested_job": -2,
                "phase": "isolated",
            }
        ]

        @contextmanager
        def lock():
            self.assertEqual(self.lock_depth, 0)
            self.lock_depth += 1
            try:
                yield
            finally:
                self.lock_depth -= 1

        def active():
            self.assertEqual(self.lock_depth, 1)
            return self.rows

        self.state = SimpleNamespace(lock=lock, active=active, db=Mock())
        runner_fleet = ModuleType("runner_fleet")
        runner_fleet.host_helper = SimpleNamespace(run=Mock())
        support = ModuleType("runner_fleet.single_probe")
        support.IsolatedMetadata = Mock()
        support.STATE_DIRECTORY = Path("/synthetic-state-must-not-be-touched")
        support.manager_stopped = Mock()
        support.validate_state_directory = Mock()
        support.verify_guest_lifetime = Mock()
        support.verify_host_lifetime_policy = Mock()
        stack.enter_context(
            patch.dict(
                sys.modules,
                {
                    "runner_fleet": runner_fleet,
                    "tools.runner_fleet.storage_identity": SimpleNamespace(
                        storage_identity=Mock()
                    ),
                    "runner_fleet.single_probe": support,
                    "runner_fleet.state": SimpleNamespace(
                        State=Mock(return_value=self.state)
                    ),
                },
            )
        )
        stack.enter_context(patch.object(sys, "path", sys.path.copy()))
        stack.enter_context(patch.object(pilot, "SUPPORT", Path("/synthetic-support")))
        stack.enter_context(
            patch.object(pilot.socket, "gethostname", return_value="kali-strix1")
        )
        stack.enter_context(
            patch.object(
                pilot.subprocess,
                "check_output",
                side_effect=["57a1a46796ff5d56b120849157a4e811e448effb", ""] * 8,
            )
        )
        for name in (
            "third_ordinary_slot_enabled",
            "light_slot_enabled",
            "mixed_slots_enabled",
        ):
            stack.enter_context(patch.object(pilot, name, return_value=False))
        self.helper = stack.enter_context(patch.object(backend, "helper"))
        stack.callback(setattr, backend, "helper", self.helper)
        stack.enter_context(patch.object(host_helper, "run"))
        self.reconcile = stack.enter_context(
            patch.object(pilot, "reconcile_stopped_direct", return_value=set())
        )

    def test_running_or_stopped_without_owner_recovery_both_hold(self):
        deferral = pilot.PreparationDeferral()
        with patch.object(pilot, "report_preparation_hold") as report:
            for observation in ("active", "inactive"):
                self.helper.return_value = {"ActiveState": observation}
                with self.assertRaises(pilot.PreparationAdmissionHeld):
                    pilot.run(Namespace(lane="cleanup", preparation_deferral=deferral))
                self.assertIs(backend.helper, self.helper)
            report.assert_called_once()
        self.reconcile.assert_not_called()
        self.helper.assert_not_called()
        self.assertEqual(self.rows[0]["phase"], "isolated")

    def test_watch_waits_interruptibly_and_resumes_original_path(self):
        stopping = Mock()
        stopping.is_set.side_effect = (False, False, False, False, True)

        def wait(seconds):
            self.assertEqual(self.lock_depth, 0)
            self.assertEqual(seconds, 60)
            if stopping.wait.call_count == 2:
                self.rows = []

        stopping.wait.side_effect = wait
        with (
            patch.object(pilot, "report_preparation_hold") as report,
            patch.object(pilot, "load_routes", return_value=[]),
            patch.object(pilot, "last_direct_route", return_value=(None, None)),
            patch.object(pilot, "next_queued_job", return_value=None) as queue,
            patch.object(pilot, "run_parallel") as admission,
        ):
            self.assertEqual(pilot.watch(Path("/synthetic-routes"), stopping), 0)
            report.assert_called_once()
            queue.assert_called_once()
            admission.assert_not_called()
        self.assertEqual(stopping.wait.call_count, 3)
        self.reconcile.assert_called_once()

    def test_nonpreparation_goes_through_original_reconciliation(self):
        self.rows = [{"repository": "runspindle-core", "requested_job": 42}]
        self.reconcile.side_effect = RuntimeError("original unexpected error")
        with self.assertRaisesRegex(RuntimeError, "original unexpected error"):
            pilot.run(Namespace(lane="cleanup"))
        self.reconcile.assert_called_once()
