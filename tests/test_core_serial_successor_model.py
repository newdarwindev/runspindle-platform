"""Synthetic-only executable oracle for the serial successor contract."""
from dataclasses import replace
from unittest import TestCase

from tools import core_serial_successor_model as model


class SuccessorSimulationTests(TestCase):
    def setUp(self):
        self.release = model.PinnedModelRelease(
            generation=4, previous_generation=3, release_sha256="a"*64,
            canonical_inputs_sha256="b"*64, completed_canary=1001, deferred_job=999,
            jobs=((1002, "validation / quality"), *((n, "fixture") for n in range(1003, 1010))),
        )
        self.reset()

    def reset(self):
        self.sim = model.SerialSuccessorSimulation(self.release, frozenset({999, 1001}))

    def inputs(self, jid):
        return model.ModelInputs("b"*64, "a"*64, jid, True, True, True)

    def worker(self, jid):
        return model.ModelWorkerProof(111, 111, 111, self.sim.request_digest(jid), True, True)

    def terminal(self, jid, claim, runner):
        return model.ModelOutcome(jid, claim, runner, runner, "success", True, True, True, True, True)

    def claim(self, jid):
        return self.sim.model_claim(jid, self.inputs(jid), self.worker(jid))

    def test_all_eight_are_serial_and_complete_without_excluded_job(self):
        for index, (jid, _) in enumerate(self.release.jobs):
            self.assertEqual(self.sim.next_review_job, jid)
            claim = self.claim(jid)
            self.assertIsNone(self.sim.next_review_job)  # no concurrent action
            self.sim.model_readback(self.terminal(jid, claim, 200+index))
        self.assertEqual(self.sim.completed, tuple(range(1002, 1010)))
        self.assertEqual(tuple(jid for jid, _ in self.sim.claims), self.sim.completed)
        self.assertIsNone(self.sim.next_review_job)
        self.assertEqual(self.sim.historical_spent, frozenset({999,1001}))

    def test_no_claim_without_separately_approved_matching_scope_and_guard(self):
        base = self.inputs(1002)
        for change in (
            {"protected_approval_sha256": ""}, {"installed_inputs_sha256": "c"*64},
            {"expected_next_job": 1003}, {"exact_queue_unassigned": False},
            {"independently_verified_prior_prefix": False}, {"idle_and_capacity_verified": False},
        ):
            with self.subTest(change=change), self.assertRaises(model.ModelRefused):
                self.reset()
                self.sim.model_claim(1002, replace(base, **change), self.worker(1002))
            self.assertEqual(self.sim.claims, ())
            self.assertIsNone(self.sim.next_review_job)

    def test_proof_must_bind_job_and_same_worker_both_lock_identities(self):
        for change in (
            {"manager_owner_pid": 112}, {"custody_owner_pid": 112}, {"challenge_sha256": "0"*64},
            {"reviewed_kernel_peer": False}, {"exact_lock_identities": False},
        ):
            with self.subTest(change=change), self.assertRaises(model.ModelRefused):
                self.reset()
                self.sim.model_claim(1002, self.inputs(1002), replace(self.worker(1002), **change))
            self.assertEqual(self.sim.claims, ())

    def test_stop_after_assignment_drift_failure_or_missing_teardown_preserves_claim(self):
        for change in (
            {"ledger_runner_id": 222}, {"job_id": 1003}, {"claim_sha256": "f"*64},
            {"exact_identity": False}, {"conclusion": "failure"}, {"conclusion": "cancelled"},
            {"conclusion": "in_progress"}, {"guest_stopped": False}, {"guest_payload_disposed": False},
            {"runner_registration_removed": False}, {"sealed_custody_verified": False},
        ):
            with self.subTest(change=change), self.assertRaises(model.ModelRefused):
                self.reset()
                claim = self.claim(1002)
                self.sim.model_readback(replace(self.terminal(1002, claim, 221), **change))
            self.assertEqual(self.sim.claims, ((1002, claim),))
            self.assertEqual(self.sim.completed, ())
            self.assertIsNone(self.sim.next_review_job)

    def test_interruption_or_double_claim_halts_with_original_marker(self):
        for interrupted in (True, False):
            self.reset()
            claim = self.claim(1002)
            if interrupted:
                self.sim.model_interrupt()
            else:
                with self.assertRaises(model.ModelRefused):
                    self.sim.model_claim(1002, self.inputs(1002), None)
            self.assertEqual(self.sim.claims, ((1002, claim),))
            self.assertIsNone(self.sim.next_review_job)

    def test_refuse_old_generation_spent_ids_and_guard_changes(self):
        for changes in (
            {"generation": 3}, {"previous_generation": 2}, {"max_parallel": 2},
            {"runtime_seconds": 1600}, {"memory_limit_bytes": 6 << 30},
            {"jobs": ((999, "validation / quality"), *self.release.jobs[1:])},
            {"jobs": ((1001, "validation / quality"), *self.release.jobs[1:])},
            {"jobs": self.release.jobs[::-1]},
        ):
            with self.subTest(changes=changes), self.assertRaises(model.ModelRefused):
                replace(self.release, **changes)
        with self.assertRaises(model.ModelRefused):
            model.SerialSuccessorSimulation(self.release, frozenset({999, 1001, 1002}))

    def test_refuse_runner_reuse_across_jobs(self):
        claim = self.claim(1002)
        self.sim.model_readback(self.terminal(1002, claim, 221))
        second = self.claim(1003)
        with self.assertRaises(model.ModelRefused):
            self.sim.model_readback(self.terminal(1003, second, 221))
        self.assertEqual(self.sim.completed, (1002,))
        self.assertIsNone(self.sim.next_review_job)
