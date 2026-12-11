"""Local fixtures for the adapter. None constitutes operational authority."""
import copy
from pathlib import Path
import tempfile
import unittest

from tools.runner_fleet.state import State
from tools.core_custody_epoch4.core_retry_evidence import EvidenceRejected
from tools.core_custody_epoch4.core_retry_gate_v1 import AuthenticatedRead, RetryGateV1
import test_core_retry_evidence as fixture


class GateTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.RetryEvidenceTests()
        self.f.setUp()
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.path = Path(self.scratch.name) / "state"
        self.state = State(self.path)
        self.addCleanup(self.state.db.close)
        self.job = {"repository": "newdarwindev/runspindle-core", "id": self.f.base["chosen_job_id"]}
        self.calls = []
        self.grant = "f" * 64
        self.right_grant = self.grant
        self.right = copy.deepcopy(self.f.base)
        self.gate = RetryGateV1(worker_source=self.left_read, reservation_source=self.right_read)

    def left_read(self, state, job):
        self.calls.append("worker")
        return AuthenticatedRead(self.grant, self.f.scope, copy.deepcopy(self.f.base))

    def right_read(self, state, job):
        self.calls.append("reservation")
        return AuthenticatedRead(self.right_grant, self.f.scope, copy.deepcopy(self.right))

    def insert_fixture_resource(self):
        self.state.db.execute("INSERT INTO resources VALUES(?,?,?,?,?,?,?,?,?)",
                              ("id", 0, "newdarwindev/runspindle-core", self.job["id"],
                               "fixture-only", "reserved", 1, 1, "{}"))

    def test_missing_or_shared_source_denied(self):
        for candidate in (RetryGateV1(), RetryGateV1(worker_source=self.left_read),
                          RetryGateV1(worker_source=self.left_read, reservation_source=self.left_read),
                          RetryGateV1(worker_source=lambda *_: None, reservation_source=self.right_read)):
            with self.assertRaises(EvidenceRejected):
                candidate.worker(self.state, self.job)

    def test_worker_does_not_spend_or_claim(self):
        self.gate.worker(self.state, self.job)
        self.assertEqual(0, self.state.db.execute("SELECT COUNT(*) FROM control").fetchone()[0])
        self.assertEqual(["worker"], self.calls)

    def test_not_in_transaction_denied(self):
        proof = self.gate.worker(self.state, self.job)
        with self.assertRaises(EvidenceRejected):
            self.gate.reservation(self.state, self.job, proof)

    def test_changed_grant_and_custody_fail_closed(self):
        proof = self.gate.worker(self.state, self.job)
        self.right_grant = "a" * 64
        with self.assertRaises(EvidenceRejected), self.state.transaction():
            self.gate.reservation(self.state, self.job, proof)
        self.right_grant = self.grant
        self.right["custody"]["original_receipt"] = "0" * 64
        with self.assertRaises(EvidenceRejected), self.state.transaction():
            self.gate.reservation(self.state, self.job, proof)

    def test_resource_and_marker_rollback_together_on_exception(self):
        proof = self.gate.worker(self.state, self.job)
        with self.assertRaisesRegex(RuntimeError, "abort"), self.state.transaction():
            self.gate.reservation(self.state, self.job, proof)
            self.insert_fixture_resource()
            raise RuntimeError("abort")
        self.assertEqual(0, self.state.db.execute("SELECT COUNT(*) FROM resources").fetchone()[0])
        self.assertEqual(0, self.state.db.execute("SELECT COUNT(*) FROM control").fetchone()[0])
        with self.state.transaction():
            self.gate.reservation(self.state, self.job, proof)
            self.insert_fixture_resource()
        self.assertEqual(1, len(self.state.active()))

    def test_marker_survives_teardown_and_reopen(self):
        proof = self.gate.worker(self.state, self.job)
        with self.state.transaction():
            self.gate.reservation(self.state, self.job, proof)
            self.insert_fixture_resource()
            self.state.db.execute("UPDATE resources SET phase='destroyed'")
        state2 = State(self.path)
        self.addCleanup(state2.db.close)
        self.assertEqual([], state2.active())
        with self.assertRaisesRegex(EvidenceRejected, "already reserved"), state2.transaction():
            self.gate.reservation(state2, self.job, proof)

    def test_second_grant_cannot_rebind_attempt(self):
        proof = self.gate.worker(self.state, self.job)
        with self.state.transaction():
            self.gate.reservation(self.state, self.job, proof)
        self.grant = self.right_grant = "a" * 64
        self.job = {"repository": "newdarwindev/runspindle-core", "id": self.f.ids["quality"]}
        for snapshot in (self.f.base, self.right):
            snapshot["chosen_job_id"] = self.job["id"]
        newer = self.gate.worker(self.state, self.job)
        with self.assertRaisesRegex(EvidenceRejected, "already been bound"), self.state.transaction():
            self.gate.reservation(self.state, self.job, newer)

    def test_second_job_same_attempt_requires_same_grant_but_is_distinct(self):
        proof = self.gate.worker(self.state, self.job)
        with self.state.transaction():
            self.gate.reservation(self.state, self.job, proof)
            self.insert_fixture_resource()
            self.state.db.execute("UPDATE resources SET phase='destroyed'")
        self.f.disposed("auth_2")
        self.job = {"repository": "newdarwindev/runspindle-core", "id": self.f.ids["quality"]}
        self.f.base["chosen_job_id"] = self.job["id"]
        self.right = copy.deepcopy(self.f.base)
        proof = self.gate.worker(self.state, self.job)
        with self.state.transaction():
            record = self.gate.reservation(self.state, self.job, proof)
        self.assertEqual("quality", record["logical_name"])
        self.assertEqual(self.grant, record["grant"])

    def test_occupied_or_uncertain_resource_fails_closed(self):
        proof = self.gate.worker(self.state, self.job)
        with self.state.transaction():
            self.insert_fixture_resource()
            self.state.db.execute("UPDATE resources SET phase='uncertain'")
        with self.assertRaisesRegex(EvidenceRejected, "capacity is occupied"), self.state.transaction():
            self.gate.reservation(self.state, self.job, proof)
