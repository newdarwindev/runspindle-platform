"""Private fault injection through the durable launcher, native State and original reader."""
from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from durable_fixture import Durable, factory, h, r, original, sha
from handoff_fixture import rollback
import guarded_install as install
from install_review import OLD, NEW, POLICY, PRIOR, SUPPORT, canonical, survey


class Installation(unittest.TestCase):
    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        c = self.c = Durable("test_before_stage")
        self.addCleanup(c.doCleanups)
        if self._testMethodName == "test_cutover_and_rollback":
            cohort = r.ROOT / "cohort"
            cohort.mkdir(mode=0o700)
            c.fixture_root = lambda: cohort
        c.setUp()
        self.root = c.m.trusted_root / "ordinary-a5-install"
        self.root.mkdir()
        self.root.chmod(0o750)
        self.current = self.root / "pair/current"
        self.g = h.generation
        self.state = self.enterContext(c.open_state())
        self.old = (r.ROOT / "rollback.tar").read_bytes()
        self.new = r.ARCHIVE.read_bytes()
        self.a, self.b = [install.check.sources(raw, digest)[1]
                          for raw, digest in ((self.old, OLD), (self.new, NEW))]
        self.pins = install.check.pins(self.a, self.b)
        self.fence = sha(b"disposable stopped fence")
        self.key = Ed25519PrivateKey.generate()
        public = self.key.public_key().public_bytes_raw()
        self.pin = h.sig.Pin(h.sig.RELEASE, "fixture-installer", public, sha(public), False)
        raw = c.certificate.read_bytes()
        cert = json.loads(raw)
        self.bound = dict(lock_identity=sha(canonical(cert["custody_lock"])),
                          manifest=cert["manifest_sha256"], original_receipt=sha(raw),
                          original_policy=cert["writer_policy_sha256"],
                          legacy_boundary=sha(canonical(cert["legacy_boundary"])))

    def observations(self):
        # Independently encode both private observations. No host access.
        def row():
            claims = [list(r) for r in self.state.db.execute("SELECT key,value FROM control ORDER BY key")]
            manager = self.state.directory / "manager.lock"
            info = manager.lstat()
            return self.pins | self.bound | dict.fromkeys(survey.OBSERVED, True) | dict(
                ledger_identity=self.c.store.ledger, claims=sha(canonical(claims)),
                manager_identity=sha(canonical([str(manager), info.st_dev, info.st_ino])), unit_definition=sha(b"fixture-service"))
        return canonical(dict(first=row(), second=row()))

    def view(self):
        # The operator's canonical bind view is represented by the actual selected
        # files in scratch. Resolve the revision from the selected dispatcher bytes.
        base = self.current if self.current.exists() else rollback
        dispatcher = (base / "service/tools/strix_pilot.py").read_bytes()
        rev = SUPPORT if SUPPORT.encode() in dispatcher else PRIOR
        names = (self.b if rev == SUPPORT else self.a)["leaves"]
        paths = {name: base / name for name in names}
        paths[POLICY] = base / POLICY if base == self.current else self.c.old.policy_path
        return install.View(rev, True, paths, self.c.m.lock_path, self.c.certificate)

    def operator(self, action):
        c = self.c
        info = self.root.stat()
        directory = [info.st_dev, info.st_ino, info.st_uid, info.st_gid, 0o750]
        observation = dict(root=sha(canonical(directory)), fence=self.fence, record=c.store.record,
            lock=self.bound["lock_identity"], receipt=self.bound["original_receipt"],
            prior_policy=self.bound["original_policy"], next_policy=sha(c.m.policy_path.read_bytes()),
            ledger=h.ledger_digest(self.state).decode(), survey=sha(self.observations()),
            installer=install.check.code_digest())
        request = install.check.request(action, observation)
        detached = h.sig.issue_release(self.pin, self.key.sign, request, 4000, 1000)
        return install.Operator(self.state, self.old, self.new, sha(canonical(self.bound)),
            detached, lambda: self.pin, lambda: self.fence, self.observations, self.view)

    def apply(self, action):
        before = h.ledger_digest(self.state)
        try:
            return install.execute(action, self.operator(action))
        finally:
            self.assertEqual(before, h.ledger_digest(self.state))
            self.assertEqual(self.c.snapshot(), self.c.artifacts)

    def stage(self):
        self.assertEqual(self.apply("stage")["phase"], "staged")
        self.assertEqual(self.view().revision, PRIOR)
        self.assertEqual(self.g.reconcile(self.state), "staged")

    def test_cutover_and_rollback(self):
        self.stage()
        self.c.blocked("wrong transition phase")
        old_inode = self.current.stat().st_ino
        self.assertEqual(self.apply("cutover")["phase"], "active")
        self.assertEqual(self.view().revision, SUPPORT)
        self.assertNotEqual(old_inode, self.current.stat().st_ino)
        self.assertEqual(self.g.reconcile(self.state), "active")
        self.c.issue()
        self.c.run_cohort()
        claims = self.state.db.execute("SELECT count(*) FROM control WHERE key LIKE '%:claim:%'").fetchone()[0]
        self.assertEqual(claims, 13)
        r.build.put(r.ROOT, "cohort.sha256", h.ledger_digest(self.state))
        self.assertEqual(self.apply("rollback")["phase"], "retired")
        self.assertEqual(self.view().revision, PRIOR)
        self.assertEqual(old_inode, self.current.stat().st_ino)
        self.assertEqual(self.g.reconcile(self.state), "retired")
        with self.c.old.locked(exclusive=False, participant="dispatcher", participant_path=self.c.worker):
            original.verify_admission(self.c.old, self.state.all_resources(), self.c.image, r.IMAGE)
        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "replay"):
            self.apply("cutover")

    def test_existing_claims(self):
        with self.state.lock(exclusive_image_maintenance=True), self.state.transaction():
            self.state.db.executemany("INSERT INTO control(key,value) VALUES (?,?)",
                [(f"historical:claim:{i}", str(i)) for i in range(13)])
        before = h.ledger_digest(self.state)
        self.stage()
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(install.main(["cutover"], self.operator("cutover")), 0)
        self.assertTrue(json.loads(out.getvalue())["keep_fenced"])
        self.apply("rollback")
        self.assertEqual(before, h.ledger_digest(self.state))

    def test_marker_sync_failure(self):
        self.stage()
        with patch.object(install, "_sync", side_effect=OSError), self.assertRaises(OSError):
            self.apply("cutover")
        self.assertEqual(self.view().revision, PRIOR)
        self.assertEqual(self.g.reconcile(self.state), "staged")
        with self.assertRaisesRegex(ValueError, "replayed installation"):
            self.apply("cutover")

    def test_missing_provider(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(install.main(["stage"]), 2)
        self.assertFalse(list(self.root.iterdir()))

    def test_wrong_action(self):
        with self.assertRaisesRegex(h.Rejected, "signature scope"):
            install.execute("stage", self.operator("cutover"))
        self.assertFalse(list(self.root.iterdir()))

    def test_stale_authority(self):
        self.c.clock = 4000
        with self.assertRaisesRegex(h.Rejected, "expired"):
            self.apply("stage")
        self.assertFalse(list(self.root.iterdir()))

    def test_wrong_pin(self):
        op = self.operator("stage")
        with self.assertRaisesRegex(ValueError, "independent"):
            install.execute("stage", replace(op, install_pin=self.c.store.pin))
        self.assertFalse(list(self.root.iterdir()))

    def test_wrong_lock(self):
        op = self.operator("stage")
        with self.assertRaisesRegex(ValueError, "split canonical"):
            install.execute("stage", replace(op, view=lambda: replace(self.view(), lock=self.c.manifest)))
        self.assertFalse(list(self.root.iterdir()))

    def test_wrong_original_receipt(self):
        self.bound["original_receipt"] = "a"*64
        with self.assertRaisesRegex(ValueError, "custody mismatch"):
            self.apply("stage")
        self.assertFalse(list(self.root.iterdir()))

    def test_wrong_rollback(self):
        with self.assertRaisesRegex(ValueError, "archive"):
            install.execute("stage", replace(self.operator("stage"), rollback=self.new))
        self.assertFalse(list(self.root.iterdir()))

    def test_split_revision(self):
        self.stage()
        op = self.operator("cutover")
        with self.assertRaisesRegex(ValueError, "split canonical"):
            install.execute("cutover", replace(op, view=lambda: replace(self.view(), revision=SUPPORT)))
        self.assertEqual(self.g.reconcile(self.state), "staged")

    def test_disagreeing_observers(self):
        op = self.operator("stage")
        doc = json.loads(self.observations())
        doc["second"]["claims"] = sha(b"unobserved")
        with self.assertRaisesRegex(ValueError, "survey"):
            install.execute("stage", replace(op, observations=lambda: canonical(doc)))
        self.assertFalse(list(self.root.iterdir()))

    def test_partial_copy(self):
        write = install._write
        def fail(path, raw, m):
            write(path, raw, m)
            raise OSError("interrupted copy")
        with patch.object(install, "_write", fail), self.assertRaisesRegex(OSError, "copy"):
            self.apply("stage")
        self.assertTrue((self.root / "pending").exists())
        self.assertFalse(self.current.exists())
        self.assertEqual(self.g.reconcile(self.state), "original")
        with self.assertRaisesRegex(ValueError, "partial"):
            self.apply("stage")

    def test_replaced_standby(self):
        self.stage()
        victim = self.current.parent / "standby" / POLICY
        victim.unlink()
        victim.symlink_to(self.c.m.policy_path)
        with self.assertRaisesRegex(ValueError, "unsealed"):
            self.apply("cutover")
        self.assertEqual(self.g.reconcile(self.state), "staged")

    def test_rename_failure(self):
        self.stage()
        with patch.object(install, "_exchange", side_effect=OSError), self.assertRaises(OSError):
            self.apply("cutover")
        self.assertEqual(self.view().revision, PRIOR)
        self.assertEqual(self.g.reconcile(self.state), "staged")
        with self.assertRaisesRegex(ValueError, "replayed installation"):
            self.apply("cutover")

    def test_lost_exchange_ack(self):
        self.stage()
        exchange = install._exchange
        def fail(pair):
            exchange(pair)
            raise OSError("lost acknowledgement")
        with patch.object(install, "_exchange", fail), self.assertRaisesRegex(OSError, "lost"):
            self.apply("cutover")
        self.assertEqual(self.view().revision, SUPPORT)
        self.assertEqual(self.g.reconcile(self.state), "staged")
        self.apply("undo-switch")
        self.assertEqual(self.view().revision, PRIOR)
        with self.assertRaisesRegex(ValueError, "replayed installation"):
            self.apply("cutover")

    def test_canonical_view_still_old(self):
        self.stage()
        previous = self.view()
        with patch.object(self, "view", return_value=previous), self.assertRaises(ValueError):
            self.apply("cutover")
        self.assertEqual(self.g.reconcile(self.state), "staged")

    def test_lost_fence_before_witness(self):
        self.stage()
        append = self.g._append

        def lose(*args):
            append(*args)
            self.fence = sha(b"changed")

        with patch.object(self.g, "_append", lose), self.assertRaisesRegex(ValueError, "lost"):
            self.apply("cutover")
        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "ambiguous"):
            self.g.reconcile(self.state)

    def test_torn_activation(self):
        self.stage()
        append = self.g._append
        def fail(*args):
            append(*args)
            raise OSError("interrupted witness")
        with patch.object(self.g, "_append", fail), self.assertRaisesRegex(OSError, "witness"):
            self.apply("cutover")
        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "ambiguous"):
            self.g.reconcile(self.state)
        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "ambiguous"):
            self.apply("undo-switch")

    def test_interrupted_rollback(self):
        self.stage()
        self.apply("cutover")
        with patch.object(install, "_exchange", side_effect=OSError), self.assertRaises(OSError):
            self.apply("rollback")
        self.assertEqual(self.g.reconcile(self.state), "retired")
        self.assertEqual(self.view().revision, SUPPORT)
        self.apply("finish-rollback")
        self.assertEqual(self.view().revision, PRIOR)


h.Signed = Installation
h.signed(protected_factory=lambda t: install.bind(factory(t)))
r.check_tree()
