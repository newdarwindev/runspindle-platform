"""Actual worker / State seams on disposable SQLite and offline evidence."""
import copy
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import strix_pilot
from tools.runner_fleet.backend import VerifiedImageReceipt
from tools.runner_fleet.state import SchemaRejected, State
from tools.core_custody_epoch4.core_retry_evidence import EvidenceRejected
from tools.core_custody_epoch4.core_retry_hooks_v1 import ClosedRetryHooks
from tools.core_custody_epoch4.core_retry_native_v1 import NativeEvidence
from tools.core_custody_epoch4.core_retry_observer_v1 import CORE
from tools.core_custody_epoch4.core_retry_registration_v1 import RetryRegistration, SHORT
import test_core_retry_observer_v1 as observed


class FixtureCustody:
    """Records lock ownership/order; not the installed custody backend."""
    test_only = False

    def __init__(self):
        self.held = False

    @contextmanager
    def locked(self, *, exclusive, participant):
        if self.held or exclusive or participant != "state":
            raise RuntimeError("wrong fixture custody locking")
        self.held = True
        try:
            yield
        finally:
            self.held = False


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.f = observed.Cases()
        self.f.setUp()
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = State(Path(self.temp.name) / "state")
        self.addCleanup(self.state.db.close)
        self.state.image_maintenance = FixtureCustody()
        self.state.image_maintenance_mode = "shared"
        self.state.ordinary_custody_transition = None
        self.job = self.f.job | {"repository": SHORT, "run_id": self.f.scope.run_id,
                                 "head_sha": self.f.scope.head, "head_branch": self.f.scope.branch}
        self.receipt = VerifiedImageReceipt(Path("/fixture/sealed-image"), self.f.scope.image, tuple(range(8)))
        guard = patch.object(VerifiedImageReceipt, "check_identity", autospec=True)
        self.check_image = guard.start()
        self.addCleanup(guard.stop)
        self.details = {"image_path": str(self.receipt.path), "image_sha256": self.receipt.sha256,
                        "run_id": self.f.scope.run_id, "workflow_id": self.f.scope.workflow_id}
        self.native_rows = []
        self.reads = []
        self.drift = False
        self.runner_removed = True
        self.native_archive = {}
        self._install_native()

    def _source(self, kind):
        def custody(state, scope):
            self.assertTrue(state.image_maintenance.held)
            self.assertEqual(kind == "reservation", state.db.in_transaction)
            self.reads.append(kind)
            return self.f.custody | ({"active_selector": "f"*64} if self.drift and kind == "reservation" else {})
        native = NativeEvidence(lambda state: copy.deepcopy(self.native_rows),
                                lambda _: copy.deepcopy(self.native_archive),
                                lambda *_: self.runner_removed,
                                lambda state, scope, rows: custody(state, scope),
                                lambda *_: 7 << 30)
        return self.f.observer(read_authority=lambda: self.f.body,
                               read_github=lambda *a: self.f.mock_get(*a),
                               read_custody=native.custody, read_teardown=native.teardown)

    def _install_native(self):
        self.registration = RetryRegistration(
            ClosedRetryHooks(self._source("worker"), self._source("reservation")), self.receipt)

    def reserve(self):
        return strix_pilot.reserve_direct_job(self.state, self.job, self.details, {},
                                             self.receipt, ordinary_retry=self.registration)

    def test_worker_and_reservation_use_existing_transaction_and_short_ledger(self):
        row = self.reserve()
        self.assertEqual(["worker", "reservation"], self.reads)
        self.assertEqual(SHORT, row["repository"])
        self.assertEqual(self.job["id"], row["details"]["ordinary_core_retry_v1"]["job_id"])
        self.assertEqual(4, self.state.db.execute("SELECT COUNT(*) FROM control").fetchone()[0])
        self.assertTrue(self.check_image.called)
        self.assertFalse(self.state.image_maintenance.held)

    def test_wrong_authority_or_custody_produces_no_rows(self):
        self.drift = True
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.assertEqual([], self.state.active())
        self.assertEqual(0, self.state.db.execute("SELECT COUNT(*) FROM control").fetchone()[0])

    def test_worker_and_state_no_configuration_behave_as_before(self):
        ordinary = strix_pilot.reserve_direct_job(self.state, self.job, self.details, {}, self.receipt)
        self.assertEqual(SHORT, ordinary["repository"])
        self.assertNotIn("ordinary_core_retry_v1", ordinary["details"])
        self.assertEqual([], self.reads)
        self.assertEqual(0, self.state.db.execute("SELECT COUNT(*) FROM control").fetchone()[0])
        with self.assertRaises(SchemaRejected):
            self.state.reserve(self.job, details=self.details, ordinary_retry=self.registration)

    def test_old_route_proof_not_substitutable_for_new_registration(self):
        with self.assertRaises(strix_pilot.RoutingError):
            strix_pilot.reserve_direct_job(self.state, self.job, self.details, {}, self.receipt,
                                           custody_proof=object(), ordinary_retry=self.registration)
        self.assertEqual([], self.reads)
        self.assertEqual([], self.state.active())

    def test_legacy_gate_and_unknown_repository_rejected(self):
        self.state.ordinary_custody_transition = object()
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.state.ordinary_custody_transition = None
        self.job["repository"] = CORE + "-shadow"
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.assertEqual([], self.reads)
        self.assertEqual([], self.state.active())

    def test_sql_resource_error_rolls_back_markers_and_never_falls_back(self):
        with patch.object(State, "_event", side_effect=RuntimeError("write failed")):
            with self.assertRaisesRegex(RuntimeError, "write failed"):
                self.reserve()
        self.assertEqual(["worker", "reservation"], self.reads)
        self.assertEqual([], self.state.active())
        self.assertEqual(0, self.state.db.execute("SELECT COUNT(*) FROM control").fetchone()[0])
        self.reserve()

    def test_prior_teardown_requires_sealed_serial_and_runner_removal(self):
        row = self.f.rows[0]
        row.update(status="completed", conclusion="success", runner_id=14, runner_name="runner-14")
        identity, serial, checksum = "1"*32, [1, 2, 3], "2"*64
        cleanup = {"schema_version": 2, "status": "verified", "logs_and_evidence": "preserved",
                   "steps": {key: "verified" for key in ("guest_stop", "guest_payload_disposal",
                                                         "runner_registration_removal")}}
        self.native_rows.append({"id": identity, "phase": "destroyed", "repository": SHORT,
                                 "requested_job": row["id"], "runner_name": row["runner_name"],
                                 "details": {"run_id": self.f.scope.run_id, "workflow_id": self.f.scope.workflow_id,
                                   "image_sha256": self.f.scope.image, "runner_id": row["runner_id"],
                                   "memory_limit_bytes": 7 << 30,
                                   "retention_custody_verified": True, "guest_payload_disposal_complete": True,
                                   "image_retained_dependencies_v1": [],
                                   "guest_payload_disposal": {"files": {"serial.log": serial},
                                                              "serial_sha256": checksum},
                                   "pilot_result": {"resource": identity, "job_name": row["name"],
                                      "workflow_blob": self.f.scope.workflow_blob, "cleanup": "verified",
                                      "cleanup_errors": [], "job": row, "cleanup_outcome": cleanup}}})
        self.native_archive = {"resource": identity, "serial": {"identity": serial, "sha256": "3"*64}}
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.native_archive["serial"]["sha256"] = checksum
        self.runner_removed = False
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.runner_removed = True
        self.reserve()

    def test_durable_dispatch_source_matches_the_signed_and_observed_scope(self):
        self.details["workflow_id"] += 1
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.assertEqual([], self.state.active())
