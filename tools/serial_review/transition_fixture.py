"""Disposable successor and predecessor, one sealed qualification throughout."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
import subprocess
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from handoff_fixture import Handoff, h, r, original, previous, rollback, layout, sha
from handoff_v2 import inventory, unpack


class Evidence:
    """Synthetic measurements and public verifier inputs."""
    def __init__(self, case):
        self.case = case
        self.signatures = {}
        report = h.REPORT
        identity = dict(kind="strix-existing-a5-v1", epoch=1, image=r.IMAGE,
                        original=sha(case.certificate.read_bytes()),
                        rollback=report["rollback_sha256"], predecessor=sha(case.old.policy_path.read_bytes()),
                        successor=sha(case.m.policy_path.read_bytes()), support=report["support_revision"],
                        release=report["archive_sha256"])
        self.record = sha(original.canonical(identity | self.extra_identity()))
        self.pins = (identity["release"], identity["support"], report["writer_inputs_sha256"], self.record)
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes_raw()
        self.key = h.sig.Pin(h.sig.RELEASE, "fixture-transition", public, sha(public), False)
        for action in ("activate", "retire"):
            digest = sha(original.canonical(dict(action=action, record=self.record)))
            self.signatures[action] = h.sig.issue_release(self.key, key.sign, digest, 6500, 1000)

    def extra_identity(self):
        return {}

    def measure(self):
        files = r.check_tree()
        for name, data in files.items():
            if name.startswith("support/"):
                self.case.assertEqual((r.SUPPORT / name[8:]).read_bytes(), data)
        self.case.assertEqual(files["installed/ordinary_generation.py"],
                              files["support/tools/runner_fleet/ordinary_generation.py"])
        old = (r.ROOT / "rollback.tar").read_bytes()
        r.build.readback(rollback, unpack(old))
        git = ["git", "-C", str(r.SUPPORT)]
        head = subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip()
        self.case.assertEqual(subprocess.check_output(git + ["status", "--porcelain"]), b"")
        self.case.assertEqual(head, h.d.SUPPORT_SHA)
        return (sha(r.ARCHIVE.read_bytes()), head, sha(original.canonical(inventory(files))),
                self.case.receipt.sha256, sha(old), sha(self.case.old.policy_path.read_bytes()),
                sha(self.case.m.policy_path.read_bytes()))

    def approved(self):
        return self.pins

    def now(self):
        return self.case.clock

    def pin(self):
        return self.key

    def release_pin(self):
        return self.case.trust[h.sig.RELEASE]

    def release_signature(self):
        return self.case.envelopes[h.sig.RELEASE, None]

    def envelope(self, action):
        return self.signatures.get(action)

    def quiescent(self):
        return True



class Store(Evidence):
    """Historical in-memory model for the f83ad9a0 packet only."""
    current = ("original", None)

    def selection(self):
        return self.current

    def compare_exchange(self, source, target):
        if self.current != source:
            return False
        self.current = target
        return True


class Transition(h.Signed):
    test_dirty_successor_refused_by_worker = Handoff.test_dirty_successor_refused_by_worker
    test_official_stage_preview_is_closed = Handoff.test_official_stage_preview_is_closed

    def qualify(self):
        self.worker = rollback / layout.WORKER
        old_policy = deepcopy(self.policy)
        old_policy["source_participants"] = previous.source_fingerprints() | {
            "dispatcher": sha(self.worker.read_bytes())}
        policy = self.m.policy_path.with_name("original.json")
        self.seal(policy, original.canonical(old_policy))
        self.bind_original(policy)
        self.legacy = self._testMethodName == "test_frozen_legacy"
        with self.open_state() as state:
            if self.legacy:
                with state.lock(), state.transaction():
                    state.db.execute("INSERT INTO resources VALUES ('prior',0,'sample',1,'prev','destroyed',1,1,'{}')")
            rows = state.all_resources()
        with self.old.locked(exclusive=False, participant="dispatcher", participant_path=self.worker):
            cert = original.certificate(self.old, self.image, self.manifest, r.IMAGE, original.freeze_legacy(rows))
            self.seal(self.certificate, original.canonical(cert))
            original.verify_admission(self.old, rows, self.image, r.IMAGE)
        self.artifacts = self.snapshot()
        self.configure()

    def bind_original(self, policy):
        self.mock(previous, "LOCK_PATH", self.m.lock_path)
        self.mock(previous, "POLICY_PATH", policy)
        for mod in (previous, original):
            self.mock(mod, "_trusted_parent", h.maintenance._trusted_parent)
        self.mock(previous.ImageMaintenance, "immutable_file", staticmethod(self.m.immutable_file))
        self.old = previous.ImageMaintenance(self.m.lock_path, policy, trusted_root=self.m.trusted_root,
                                             owner_uid=self.m.owner_uid, group_gid=self.m.group_gid)

    def configure(self):
        self.store = Store(self)
        self.mock(h.generation, "PROTECTED", self.store)

    def snapshot(self):
        return [(p.stat().st_ino, p.stat().st_ctime_ns, sha(p.read_bytes())) for p in
                (self.image, self.manifest, self.certificate, self.old.policy_path, self.m.lock_path)]

    def pins(self):
        pins = super().pins()
        selector = dict(record=self.store.record, routes=pins["active_selector"])
        return pins | {"active_selector": sha(original.canonical(selector))}

    def issue(self):
        if self.store.selection()[0] == "active":
            super().issue()

    def advance(self, action):
        with self.open_state() as state:
            before = h.ledger_digest(state)
            try:
                h.generation.advance(state, action)
            finally:
                self.assertEqual(before, h.ledger_digest(state))
                self.assertEqual(self.snapshot(), self.artifacts)

    def worker_fixtures(self):
        super().worker_fixtures()
        self.advance("stage")
        if self._testMethodName != "test_interrupted_activation":
            self.advance("activate")

    def blocked(self, reason):
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch()
        error = stopped.exception.__cause__.__cause__
        self.assertIsInstance(error, h.maintenance.ImageMaintenanceError)
        self.assertIn(reason, str(error.__cause__ or error))
        self.empty()

    def test_interrupted_activation(self):
        with patch.object(self.store, "compare_exchange", return_value=False):
            with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "uncertain publication"):
                self.advance("activate")
        self.assertEqual(self.store.current, ("staged", self.store.record))
        self.blocked("wrong transition phase")
        with self.old.locked(exclusive=False, participant="dispatcher", participant_path=self.worker):
            original.verify_admission(self.old, [], self.image, r.IMAGE)
        self.store.signatures["activate"] = self.store.signatures["retire"]
        with self.assertRaises(h.maintenance.ImageMaintenanceError) as blocked:
            self.advance("activate")
        self.assertIn("signature scope", str(blocked.exception.__cause__))
        self.assertEqual(self.store.current[0], "staged")

    def test_cross_pairs(self):
        for m, worker, error in ((self.old, Path(h.d.__file__), previous.ImageMaintenanceError),
                                 (self.m, self.worker, h.maintenance.ImageMaintenanceError)):
            with self.assertRaisesRegex(error, "dispatcher source"), m.locked(
                    exclusive=False, participant="dispatcher", participant_path=worker):
                self.fail("mixed dispatcher")
        for m, policy, mod in ((self.old, self.m.policy_path, previous), (self.m, self.old.policy_path, h.maintenance)):
            with patch.object(mod, "POLICY_PATH", policy), patch.object(m, "policy_path", policy):
                with self.assertRaisesRegex(mod.ImageMaintenanceError, "fingerprints"):
                    m._policy()
        with self.m.locked(exclusive=False, participant="state"):
            with self.assertRaisesRegex(previous.ImageMaintenanceError, "no longer matches"):
                original.verify_admission(self.m, [], self.image, r.IMAGE)
        self.empty()

    def test_partial_publication_after_launcher(self):
        path = r.SERVICE / layout.MODULES / "core_retry_signatures_v2.py"
        raw = path.read_bytes()
        path.unlink()
        try:
            self.blocked("partial release")
        finally:
            r.build.put(r.TREE, str(path.relative_to(r.TREE)), raw)

    def test_untrusted(self):
        self.store.key = replace(self.store.key, signer="different")
        self.blocked("signature scope")

    def test_forged_package_signature(self):
        raw = self.store.release_signature()
        envelope = h.sig.document(raw)
        envelope["signature"] = "0"*128
        self.envelopes[h.sig.RELEASE, None] = h.v.canonical(envelope)
        self.blocked("invalid Ed25519 signature")

    def test_same_key(self):
        self.store.key = self.store.release_pin()
        self.blocked("shared release key")

    def test_mismatched_record(self):
        self.store.pins = (*self.store.pins[:3], "0"*64)
        self.blocked("transition record differs")

    def test_late_retirement(self):
        claim = h.v.Registration.claim
        def change(registration, *args):
            result = claim(registration, *args)
            self.store.current = ("retired", self.store.record)
            return result
        with patch.object(h.v.Registration, "claim", change):
            with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "replay"):
                self.dispatch()
        self.assertTrue(any(q.startswith("INSERT INTO control") for q in self.trace))
        self.assertIn("ROLLBACK", self.trace)
        self.empty()

    def test_retirement_needs_separate_approval(self):
        self.store.signatures["retire"] = self.store.signatures["activate"]
        with self.assertRaises(h.maintenance.ImageMaintenanceError) as stopped:
            self.advance("retire")
        self.assertIn("signature scope", str(stopped.exception.__cause__))
        self.assertEqual(self.store.selection()[0], "active")

    def test_unconfigured(self):
        self.mock(h.generation, "PROTECTED", None)
        self.blocked("transition unavailable")

    def test_expired(self):
        self.clock = 6500
        self.blocked("expired signature")

    def test_wrong_measurements(self):
        measurements = self.store.measure()
        for i in range(len(measurements)):
            wrong = list(measurements)
            wrong[i] = "0"*len(wrong[i])
            with self.subTest(index=i), patch.object(self.store, "measure", return_value=tuple(wrong)):
                self.blocked("installed release differs")

    def test_wrong_lock(self):
        self.policy["lock_identity"]["inode"] += 1
        with patch.object(self.m, "_policy", return_value=self.policy):
            with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "lock identity differs"):
                self.dispatch()
        self.empty()

    def test_revoked_in_reservation(self):
        original_provider = self.provider
        def revoke(receipt):
            self.store.key = replace(self.store.key, revoked=True)
            return original_provider(receipt)
        self.mock(self, "provider", revoke)
        with self.assertRaisesRegex(h.support.SchemaRejected, "durable image reference") as stopped:
            self.dispatch()
        self.assertIn("revoked", str(stopped.exception.__cause__.__cause__))
        self.assertIn("ROLLBACK", self.trace)
        self.empty()

    def test_no_unsigned_reservation(self):
        with self.open_state() as state, state.lock():
            with self.assertRaisesRegex(h.support.SchemaRejected, "durable image") as blocked:
                state.reserve(self.rows["auth_2"] | {"repository": h.v.SHORT}, details=self.details)
            self.assertIn("selected V2", str(blocked.exception.__cause__))
        self.empty()

    def test_frozen_legacy(self):
        self.finish("auth_2")
        with self.open_state() as state, state.lock():
            rows = state.all_resources()
            self.assertEqual(rows[0]["id"], "prior")
            with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "historical boundary"):
                h.generation.verify_admission(self.m, rows[1:], self.image, r.IMAGE)
        self.advance("retire")
        with self.old.locked(exclusive=False, participant="dispatcher", participant_path=self.worker):
            original.verify_admission(self.old, rows, self.image, r.IMAGE)

    def test_republish_ineligible(self):
        from rollback_support import stage_image
        # Test-only root redirects the pinned stager to the same synthetic image.
        with self.open_state() as state, patch.object(self.old, "test_only", True):
            with self.assertRaisesRegex(previous.ImageMaintenanceError, "destination already exists"):
                stage_image.stage_image(self.image, self.manifest, state=state,
                                        maintenance=self.old, ordinary_generation=True)
        self.finish("auth_2")
        with self.open_state() as state, patch.object(self.old, "test_only", True):
            with self.assertRaisesRegex(previous.ImageMaintenanceError, "namespace-disjoint"):
                stage_image.stage_image(self.image, self.manifest, state=state,
                                        maintenance=self.old, ordinary_generation=True)
        self.assertEqual(self.snapshot(), self.artifacts)

    def test_unsettled_retirement(self):
        self.success()
        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "unsettled"):
            self.advance("retire")
        self.assertEqual(self.store.current[0], "active")

    def test_all_phases_through_serial_worker(self):
        super().test_all_phases_through_serial_worker()
        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "replay"):
            self.advance("activate")
        self.advance("retire")
        for action in ("stage", "activate", "retire"):
            with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "replay"):
                self.advance(action)
        with self.open_state() as state:
            rows = state.all_resources()
            self.assertEqual(h.ledger_digest(state), (r.ROOT / "cohort.sha256").read_bytes())
            with self.old.locked(exclusive=False, participant="dispatcher", participant_path=self.worker):
                original.verify_admission(self.old, rows, self.image, r.IMAGE)
            with state.lock(), self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "replay"):
                h.generation.verify_admission(self.m, rows, self.image, r.IMAGE)
        self.assertEqual(self.snapshot(), self.artifacts)


if __name__ == "__main__":
    h.Signed = Transition
    h.signed()
    r.check_tree()
