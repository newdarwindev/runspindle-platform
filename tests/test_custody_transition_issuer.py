"""Offline fixtures for the inactive v2 issuer. Never use installed paths."""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import stat
import unittest
from unittest.mock import patch

from tests import test_stage_image as fixture
from tools.runner_fleet import custody_transition_issuer as issuer, state as fleet_state
from tools.runner_fleet.custody_transition import SCOPE, TransitionRejected, canonical
from tools.runner_fleet.custody_transition_gate import TransitionGate
from tools.runner_fleet.stage_image import ReadOnlyStagingLedger


def sha(data):
    return hashlib.sha256(data).hexdigest()


class IssuerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.StageImageTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.root = self.fixture.root
        self.images = self.fixture.images
        self.m = self.fixture.maintenance
        self.state = fleet_state.State(self.root / "ledger")
        self.addCleanup(self.state.db.close)
        self.state.image_maintenance = self.m
        self.ledger = ReadOnlyStagingLedger(self.state.directory)
        manager = self.ledger.directory / "manager.lock"
        manager.touch(mode=0o600, exist_ok=False)
        info = manager.stat()
        self.image, manifest = self.fixture._stage_generation(self.ledger)
        self.image = Path(self.image)
        self.final = self.images / "dispatcher-transition-v2"
        self.request_dir = self.images / "dispatcher-transition-approvals"
        self.request_dir.mkdir(mode=0o700)
        self.receipt = self.image.parent / "qualification.json"
        self.original = {file: file.read_bytes() for file in (
            self.image, self.receipt, manifest, self.m.policy_path,
        )}
        old = json.loads(self.original[self.receipt])
        previous = Path(fixture.__file__).resolve()
        self.worker = self.root / "fixture-worker.py"
        self.worker.write_bytes(b"fixture dispatcher v2\n")
        self.state_source = Path(fleet_state.__file__).resolve()
        here = Path(issuer.__file__).resolve().parent
        verifier = sha(canonical({name: sha((here / name).read_bytes()) for name in (
            "custody_transition.py", "custody_transition_gate.py",
        )}))
        policy = deepcopy(self.m._policy())
        policy["source_participants"].update(dispatcher=sha(self.worker.read_bytes()),
                                              state=sha(self.state_source.read_bytes()))
        self.cohort = dict(repository="newdarwindev/runspindle-core", run_id=100,
                           attempt=2, workflow_id=10, head_sha="1" * 40, job_ids=[123, 124])
        candidate = dict(dispatcher_sha256=sha(self.worker.read_bytes()), verifier_sha256=verifier,
                         writer_policy_sha256=sha(canonical(policy)))
        receipt_sha = sha(self.original[self.receipt])
        old_dispatcher = sha(previous.read_bytes())
        content = {
            "version": 2, "scope": SCOPE, "epoch": 7,
            "predecessor": {"receipt_sha256": receipt_sha, "dispatcher_sha256": old_dispatcher,
                            "writer_policy_sha256": old["writer_policy_sha256"]},
            "candidate": candidate,
            "preserved": {key: old[key] for key in (
                "image_sha256", "image_identity", "manifest_sha256", "manifest_identity",
                "directory_identity", "custody_lock", "legacy_boundary",
            )},
        }
        raw = canonical(content)
        selector = canonical({"epoch": 7, "record_sha256": sha(raw),
            "legacy_receipt_sha256": receipt_sha, "legacy_dispatcher_sha256": old_dispatcher,
            **candidate, "job_cohort": self.cohort})
        self.expected = {"selection.json": selector, "writer-policy.json": canonical(policy),
                         "sha256-" + sha(raw) + ".json": raw}
        self.plan = dict(version=2, scope=SCOPE, epoch=7, image_sha256=self.fixture.sha,
            legacy_receipt_sha256=receipt_sha, legacy_dispatcher_path=str(previous),
            legacy_dispatcher_sha256=old_dispatcher, dispatcher_path=str(self.worker),
            state_source_path=str(self.state_source), state_source_sha256=sha(self.state_source.read_bytes()),
            issuer_sha256=sha(Path(issuer.__file__).read_bytes()), selector_sha256=sha(selector),
            job_cohort=self.cohort, ledger_path=str(self.ledger.directory),
            manager_lock={"device": info.st_dev, "inode": info.st_ino, "uid": info.st_uid,
                          "gid": info.st_gid, "mode": stat.S_IMODE(info.st_mode)}, **candidate)

    def approved(self, **changes):
        raw = canonical(self.plan | changes)
        digest = sha(raw)
        path = self.request_dir / (digest + ".json")
        path.write_bytes(raw)
        path.chmod(0o444)
        return digest

    def publish(self, approval):
        with self.m.locked(exclusive=True, participant="stage_image"):
            with patch.object(self.m, "seal_file", side_effect=self.fixture._seal_fixture):
                return issuer.publish_reviewed_transition(self.m, self.ledger, approval)

    def check_original(self):
        for path, raw in self.original.items():
            self.assertEqual(path.read_bytes(), raw)

    def test_publish_exact_and_read_back_both_attempt_outcomes(self):
        approval = self.approved()
        self.assertEqual(self.publish(approval), self.plan["selector_sha256"])
        self.assertEqual({p.name: p.read_bytes() for p in self.final.iterdir()}, self.expected)
        self.assertIsNone(self.state.ordinary_custody_transition)
        gate = TransitionGate(self.worker, self.state_source, self.plan["selector_sha256"])
        job = {k: v for k, v in self.cohort.items() if k != "job_ids"} | {"id": 123}
        proof = gate.worker(self.state, self.image, self.fixture.sha, self.worker, job)
        self.assertEqual(proof.selector_sha256, self.plan["selector_sha256"])
        with self.assertRaisesRegex(TransitionRejected, "job_outside_reviewed_scope"):
            gate.worker(self.state, self.image, self.fixture.sha, self.worker, job | {"attempt": 3})
        with self.assertRaisesRegex(TransitionRejected, "issuer_target_already_exists"):
            self.publish(approval)
        with self.m.locked(exclusive=True, participant="stage_image"):
            self.assertEqual(issuer.verify_original_rollback(self.m, self.ledger, approval),
                             self.plan["legacy_dispatcher_sha256"])
        self.check_original()

    def test_missing_shared_or_unapproved_lock_refuses(self):
        approval = self.approved()
        with self.assertRaisesRegex(TransitionRejected, "issuer_requires_exclusive_custody"):
            issuer.publish_reviewed_transition(self.m, self.ledger, approval)
        with self.m.locked(exclusive=False, participant="stage_image"):
            with self.assertRaisesRegex(TransitionRejected, "issuer_requires_exclusive_custody"):
                issuer.publish_reviewed_transition(self.m, self.ledger, approval)
        with self.assertRaises(OSError):
            self.publish("0" * 64)
        self.assertFalse(self.final.exists())
        self.check_original()

    def test_independent_pin_mismatches_are_rejected_without_creation(self):
        for key, intended in (
            ("selector_sha256", "issuer_selector_not_independently_reviewed"),
            ("legacy_receipt_sha256", "issuer_original_receipt_changed"),
            ("verifier_sha256", "issuer_verifier_drift"),
            ("dispatcher_sha256", "issuer_source_drift"),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(TransitionRejected, intended):
                self.publish(self.approved(**{key: "0" * 64}))
        with self.assertRaisesRegex(TransitionRejected, "job_outside_reviewed_scope"):
            self.publish(self.approved(job_cohort=self.cohort | {"repository": "newdarwindev/runspindle"}))
        self.assertFalse(self.final.exists())
        self.check_original()

    def test_real_outstanding_reservation_blocks_issuer(self):
        self.state.reserve({"repository": "runspindle-core", "id": 123}, details={
            "image_path": str(self.image), "image_sha256": self.fixture.sha,
        })
        with self.assertRaisesRegex(TransitionRejected, "issuer_active_or_uncertain_resource"):
            self.publish(self.approved())
        self.assertFalse(self.final.exists())
        self.check_original()

    def test_interrupted_rename_leaves_unselectable_evidence(self):
        with patch.object(issuer, "_rename_noreplace", side_effect=OSError("fixture interruption")):
            with self.assertRaisesRegex(OSError, "fixture interruption"):
                self.publish(self.approved())
        self.assertFalse(self.final.exists())
        self.assertEqual(len(list(self.images.glob(".dispatcher-transition-inert-*"))), 1)
        self.check_original()


if __name__ == "__main__":
    unittest.main()
