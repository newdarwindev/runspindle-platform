"""No live guests or GitHub activity: exercise deferral with disposable state."""

from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from tools.runner_fleet.preparation_hold import PreparationDeferral, PreparationHold
from tools.runner_fleet.state import State


class PreparationDeferralTests(unittest.TestCase):
    def test_holds_admission_until_an_independent_recovery_and_reads_only(self):
        with tempfile.TemporaryDirectory() as root:
            state = State(Path(root))
            with closing(state.db):
                row = state.reserve({"repository": "runspindle-platform", "id": -2})
                before = state.db.total_changes
                gate = PreparationDeferral()
                notices: list[PreparationHold] = []
                admitted = []
                for _ in range(20):
                    if gate.poll(state.active, notices.append) is None:
                        admitted.append(True)
                self.assertEqual(notices, [PreparationHold(row["id"], 0, "reserved")])
                self.assertEqual(admitted, [])
                self.assertEqual(state.db.total_changes, before)
                self.assertEqual(state.active(), [row])

                # Simulate the builder stopping at isolation. No guest liveness
                # probe is required: the active row holds capacity either way.
                state.update(row, "isolated", evidence="retained")
                for _ in range(20):
                    self.assertEqual(
                        gate.poll(state.active, notices.append), notices[-1]
                    )
                self.assertEqual(len(notices), 2)
                self.assertEqual(notices[-1].phase, "isolated")
                self.assertEqual(state.active()[0]["details"]["evidence"], "retained")

                # The caller supplies a durable state change, not the guard.
                state.update(row, "destroyed", cleanup_verified=True)
                self.assertIsNone(gate.poll(state.active, notices.append))
                self.assertEqual(len(notices), 2)

    def test_ordinary_rows_are_not_intercepted_and_surprise_rows_fail_closed(self):
        gate = PreparationDeferral()
        notices: list[PreparationHold] = []
        ordinary = {"repository": "runspindle-core", "requested_job": 102}
        prep = {
            "repository": "runspindle-platform",
            "requested_job": -2,
            "id": "b" * 32,
            "slot": 0,
            "phase": "uncertain",
        }
        self.assertIsNone(gate.poll(lambda: [ordinary], notices.append))
        with self.assertRaisesRegex(ValueError, "cannot share"):
            gate.poll(lambda: [prep, ordinary], notices.append)
        for malformed in (prep | {"phase": "surprise"}, prep | {"slot": 1}):
            with self.assertRaisesRegex(ValueError, "malformed"):
                gate.poll(lambda: [malformed], notices.append)
        self.assertEqual(notices, [])

    def test_unrelated_state_read_failure_is_not_swallowed(self):
        gate = PreparationDeferral()

        def rejected():
            raise RuntimeError("reader rejected")

        with self.assertRaisesRegex(RuntimeError, "reader rejected"):
            gate.poll(rejected, lambda _: self.fail("unexpected notice"))
