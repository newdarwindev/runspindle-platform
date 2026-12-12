"""Offline regressions for absence, ownership and freshness of stop evidence."""

import os
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from tools import strix_pilot
from tools.runner_fleet import host_helper
from tools.runner_fleet.state import State


def stopped_guest(identity, slot, *, pid="0"):
    now = time.monotonic_ns()
    service = host_helper.unit(slot)
    return {
        "observation_version": 1, "observation_ok": True, "slot": slot,
        "resource_id": identity, "Id": service, "unit": service,
        "LoadState": "loaded", "ActiveState": "inactive", "SubState": "dead",
        "MainPID": pid, "ControlGroup": "",
        "observed_start_ns": now, "observed_end_ns": now,
    }


class StoppedObservationTests(unittest.TestCase):
    def reject(self, delta=None, missing=None, *, absent=True, expected_owner="old"):
        observed = stopped_guest("old", 0)
        cutoff = observed["observed_start_ns"]
        if delta:
            observed.update(delta)
        if missing:
            observed.pop(missing)
        self.assertFalse(host_helper.stopped_evidence(
            observed, 0, expected_owner, earliest_ns=cutoff,
            now_ns=time.monotonic_ns(), cgroup_absent=absent,
        ))

    def test_missing_and_invalid_pid(self):
        self.reject(missing="MainPID")
        for value in (None, "", False, 0.0, "00", " 0", -1, 27, "89"):
            with self.subTest(value=value):
                self.reject({"MainPID": value})

    def test_wrong_resource_slot_unit_state_or_failed_read(self):
        for delta in (
            {"slot": False}, {"slot": 1}, {"Id": "unknown.service"},
            {"unit": "unknown.service"}, {"observation_ok": False},
            {"observation_version": True}, {"ActiveState": "failed"},
            {"ActiveState": "active"}, {"SubState": "running"}, {"LoadState": "not-found"},
            {"ControlGroup": "/elsewhere"}, {"resource_id": None},
        ):
            with self.subTest(delta=delta):
                self.reject(delta)
        self.reject(missing="ControlGroup")
        self.reject(expected_owner="new")
        self.reject(absent=False)

    def test_future_reversed_stale_or_pre_transition_evidence(self):
        for delta in (
            {"observed_start_ns": 0}, {"observed_end_ns": 0},
            {"observed_end_ns": 2**62}, {"observed_start_ns": True},
        ):
            with self.subTest(delta=delta):
                self.reject(delta)
        with patch.object(host_helper.time, "monotonic_ns", return_value=1):
            observed = stopped_guest("old", 0)
        for earliest, now in ((2, 2), (0, 10_000_000_001)):
            with self.subTest(earliest=earliest, now=now):
                self.assertFalse(host_helper.stopped_evidence(
                    observed, 0, "old", earliest_ns=earliest, now_ns=now, cgroup_absent=True,
                ))

    def test_explicit_zero_with_verified_state(self):
        after_stop = time.monotonic_ns()
        for pid in ("0", 0):
            observation = stopped_guest("old", 0, pid=pid)
            self.assertTrue(host_helper.stopped_evidence(
                observation, 0, "old", earliest_ns=after_stop,
                now_ns=time.monotonic_ns(), cgroup_absent=True,
            ))

    def test_command_exit_and_duplicate_properties(self):
        good = "Id=runspindle-vm-0.service\nLoadState=loaded\nActiveState=inactive\nSubState=dead\nMainPID=0\nControlGroup=\n"
        with TemporaryDirectory() as directory:
            with patch.object(host_helper, "ROOT", Path(directory)):
                for returncode, output, expected in (
                    (0, good, True), (1, good, False),
                    (0, good+"MainPID=0\n", False), (0, good+"invalid\n", False),
                ):
                    with self.subTest(returncode=returncode, output=output):
                        with patch.object(host_helper, "run", return_value=CompletedProcess(
                            [], returncode, stdout=output,
                        )):
                            self.assertIs(host_helper.observe(0)["observation_ok"], expected)

    def test_privileged_stop_never_hands_back_missing_or_stale_proof(self):
        owner = "a"*32
        for delta in ({"MainPID": None}, {"MainPID": False}, {"observed_start_ns": 1}):
            with self.subTest(delta=delta):
                def observe(slot):
                    return stopped_guest(owner, slot) | delta
                with (
                    patch.object(host_helper, "observe", side_effect=observe),
                    patch.object(host_helper, "run"),
                    patch.object(host_helper, "confirmed_cgroup_absent", return_value=True),
                    patch.object(host_helper, "prepare_original_archive") as archive,
                    patch.object(host_helper.os, "chown") as chown,
                ):
                    with self.assertRaisesRegex(RuntimeError, "termination uncertain"):
                        host_helper.stop(0, owner)
                    archive.assert_not_called()
                    chown.assert_not_called()


class DirectSlotTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.state = State(root / "state")
        self.addCleanup(self.state.db.close)
        self.backend = Mock(ROOT=root)
        (root / "slots" / "0").mkdir(parents=True)
        self.evidence = root/"original.log"
        self.evidence.write_bytes(b"keep this evidence")
        self.first = self.state.reserve(self.job(101), details={
            "isolated_direct_pilot": True, "image_sha256": strix_pilot.IMAGE_SHA,
            "workflow_id": strix_pilot.VALIDATION_WORKFLOWS["newdarwindev/runspindle-core"],
            "original_retention_complete": True, "run_id": 123,
        })
        self.state.update(self.first, "uncertain")
        self.first = next(x for x in self.state.active() if x["id"] == self.first["id"])
        self.state.reserve(self.job(102))

    @staticmethod
    def job(job_id):
        return {"id": job_id, "repository": "runspindle-core", "run_id": 123,
                "labels": ["runspindle-strix-direct-123-1-quality"]}

    def assert_slot_held(self, old, claim_id=103):
        self.assertIn(old["id"], {x["id"] for x in self.state.active()})
        with self.assertRaisesRegex(RuntimeError, "Capacity exhausted"):
            self.state.reserve(self.job(claim_id))
        self.assertEqual(self.evidence.read_bytes(), b"keep this evidence")

    def test_missing_invalid_and_stale_stop_do_not_release_or_mutate_evidence(self):
        for invalid in ("missing", "invalid", "stale", "wrong_owner"):
            def receive(action, slot):
                evidence = stopped_guest(self.first["id"], slot)
                if invalid == "missing":
                    del evidence["MainPID"]
                if invalid == "invalid":
                    evidence["MainPID"] = False
                if invalid == "stale":
                    evidence["observed_start_ns"] = 1
                if invalid == "wrong_owner":
                    evidence["resource_id"] = "previous-owner"
                return evidence
            with (
                self.subTest(case=invalid),
                patch.object(host_helper, "confirmed_cgroup_absent", return_value=True),
                patch.object(strix_pilot, "dispose_stopped_payload") as dispose,
                patch.object(strix_pilot, "seal_retained_archive") as archive,
                patch.object(strix_pilot, "remove_owned_runner") as remove,
            ):
                with self.assertRaisesRegex(RuntimeError, "occupied or unresolved"):
                    strix_pilot.reconcile_stopped_resource(self.state, self.backend, receive, self.first)
                self.assert_slot_held(self.first)
                dispose.assert_not_called()
                archive.assert_not_called()
                remove.assert_not_called()
                self.assertEqual(self.state.active()[0]["phase"], "uncertain")

    def test_valid_independent_cleanup_releases_exactly_one_claim(self):
        def receive(action, slot):
            return stopped_guest(self.first["id"], slot)
        with (
            patch.object(host_helper, "confirmed_cgroup_absent", return_value=True),
            patch.object(strix_pilot, "remove_owned_runner") as remove,
        ):
            remove.side_effect = strix_pilot.RunnerCleanupPending("runner still present")
            with self.assertRaises(strix_pilot.RunnerCleanupPending):
                strix_pilot.reconcile_stopped_resource(self.state, self.backend, receive, self.first)
            self.assert_slot_held(self.first)
            remove.side_effect = None
            strix_pilot.reconcile_stopped_resource(self.state, self.backend, receive, self.first)
            replacement = self.state.reserve(self.job(103), details=self.first["details"])
            self.assertEqual(replacement["slot"], self.first["slot"])
            self.assertNotEqual(replacement["id"], self.first["id"])
            self.state.update(replacement, "uncertain")
            replacement = next(x for x in self.state.active() if x["id"] == replacement["id"])
            with self.assertRaisesRegex(RuntimeError, "occupied or unresolved"):
                strix_pilot.reconcile_stopped_resource(self.state, self.backend, receive, replacement)
            self.assert_slot_held(replacement, 104)
            self.assertEqual(remove.call_count, 2)

    def test_dispatch_finalizer_never_mutates_after_missing_fresh_pid(self):
        def receive(action, slot, *args):
            if action == "stop":
                return None
            observation = stopped_guest(self.first["id"], slot)
            del observation["MainPID"]
            return observation
        slot_path = Mock()
        with (
            patch.object(host_helper, "confirmed_cgroup_absent", return_value=True),
            patch.object(strix_pilot, "dispose_stopped_payload") as dispose,
            patch.object(strix_pilot, "seal_retained_archive") as archive,
            patch.object(strix_pilot, "remove_owned_runner") as runner,
        ):
            steps, errors = strix_pilot.cleanup_direct_guest(
                self.state, self.first, self.backend, receive, slot_path,
                "newdarwindev/runspindle-core", self.job(101)["labels"][0], None, {},
            )
        self.assertTrue(errors)
        self.assertEqual(steps, {"guest_stop": "uncertain",
            "guest_payload_disposal": "not_attempted", "runner_registration_removal": "not_attempted"})
        for action in (slot_path, dispose, archive, runner):
            action.assert_not_called()
        self.assert_slot_held(self.first)
