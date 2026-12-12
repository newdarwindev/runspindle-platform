"""Disposable signed qualification using the installed durable generation reader."""
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from transition_fixture import Transition, Evidence, h, r, original, sha


def ledger_pin(directory):
    entries = []
    for name in ("manager.lock", "fleet.sqlite"):
        path = directory / name
        info = path.stat()
        entries.append([str(path), info.st_dev, info.st_ino])
    return sha(original.canonical(entries))


class Authority(Evidence):
    def extra_identity(self):
        case = self.case
        root = case.m.trusted_root
        self.ledger = ledger_pin(case.directory)
        roots = [original.directory_identity(case.m, root / name) for name in h.generation._ROOTS]
        identity = dict(root=str(root), directories=roots, ledger=self.ledger)
        self.domain = sha(original.canonical(identity))
        return dict(kind="strix-durable-a5-v1", domain=self.domain)

    def selection(self):
        with self.case.m.locked(exclusive=False, participant="state"):
            return h.generation._selection(self.case.m)


SignedBase = h.Signed
active_authority = []


def factory(reader_type):
    def callback(name):
        def fresh(*args):
            a, = active_authority
            if name in ("identity", "ledger"):
                return a.domain if name == "identity" else a.ledger
            return getattr(a, name)(*args)
        return fresh
    return reader_type(**{name: callback(name) for name in reader_type.__dataclass_fields__})


def wire(case):
    case.assertFalse(active_authority)
    active_authority.append(case.store)
    case.addCleanup(active_authority.clear)
    # Native metadata and bytes are checked. The filesystem immutable bit is synthetic.
    case.mock(case.m, "seal_file", lambda path, uid, mode: case.assertTrue(
        case.m.immutable_file(path, uid, mode=mode)))


class Durable(Transition):
    def configure(self):
        with self.open_state() as state, state.lock():
            for name in h.generation._ROOTS:
                path = self.m.trusted_root / name
                path.mkdir()
                path.chmod(0o750)
            self.store = Authority(self)
            for name in h.generation._ROOTS:
                marker = dict(kind="ordinary-a5-checkpoint-v1", domain=self.store.domain,
                              sequence=0, phase="original", record=self.store.record)
                self.seal(self.m.trusted_root / name / "original", original.canonical(marker))
        wire(self)

    def worker_fixtures(self):
        SignedBase.worker_fixtures(self)
        if self._testMethodName != "test_before_stage":
            self.advance("stage")
            if self._testMethodName != "test_interrupted_activation":
                self.advance("activate")

    def leaf(self, phase, index=0):
        return self.m.trusted_root / h.generation._ROOTS[index] / phase

    def test_before_stage(self):
        self.blocked("wrong transition phase")
        with self.open_state() as state, state.lock():
            with self.assertRaisesRegex(h.support.SchemaRejected, "durable image") as stopped:
                state.reserve(self.rows["auth_2"] | {"repository": h.v.SHORT}, details=self.details)
            self.assertIn("wrong transition phase", str(stopped.exception.__cause__))

    def test_interrupted_activation(self):
        self.blocked("wrong transition phase")
        self.store.signatures["activate"] = self.store.signatures["retire"]
        with self.assertRaises(h.maintenance.ImageMaintenanceError) as stopped:
            self.advance("activate")
        self.assertIn("signature scope", str(stopped.exception.__cause__))
        self.assertEqual(self.store.selection()[0], "staged")

    def test_expiry_between_publications(self):
        append = h.generation._append
        def expire(*args):
            append(*args)
            self.clock = 6500
        with patch.object(h.generation, "_append", expire):
            with self.assertRaisesRegex(h.Rejected, "expired signature"):
                self.advance("retire")
        self.assertTrue(self.leaf("retired").exists())
        self.assertFalse(self.leaf("retired", 1).exists())
        self.blocked("ambiguous")

    def test_nested_provider(self):
        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "mixed protected"):
            with h.generation.protected(h.generation.PROTECTED):
                self.fail("overlapping authority binding")

    def test_truncated_witness(self):
        path = self.leaf("active", 1)
        partial = path.read_bytes()[:-1]
        path.unlink()
        self.seal(path, partial)
        self.blocked("selector record mismatch")

    def test_unsettled_retirement(self):
        self.success()
        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "unsettled"):
            self.advance("retire")
        self.assertEqual(self.store.selection()[0], "active")

    def test_late_retirement(self):
        claim = h.v.Registration.claim
        def change(registration, *args):
            result = claim(registration, *args)
            self.leaf("active").unlink()
            return result
        with patch.object(h.v.Registration, "claim", change):
            with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "ambiguous"):
                self.dispatch()
        self.assertTrue(any(q.startswith("INSERT INTO control") for q in self.trace))
        self.assertIn("ROLLBACK", self.trace)
        self.empty()

    def test_retired_snapshot_replay(self):
        self.advance("retire")
        self.leaf("retired").unlink()
        self.blocked("ambiguous")
        with self.open_state() as state, self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "ambiguous"):
            h.generation.reconcile(state)

    def test_wrong_directory(self):
        self.store.domain = "0"*64
        self.blocked("untrusted selector identity")

    def test_missing_anchor(self):
        self.leaf("original").unlink()
        self.blocked("ambiguous")

    def test_mixed_marker(self):
        self.leaf("active").unlink()
        self.seal(self.leaf("active"), self.leaf("staged").read_bytes())
        self.blocked("selector record mismatch")

    def test_wrong_manager(self):
        manager = self.directory / "manager.lock"
        manager.rename(self.directory / "previous.lock")
        manager.touch()
        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "wrong ledger"):
            self.dispatch()
        self.assertIn("ROLLBACK", self.trace)
        self.empty()

    def test_shared_cannot_publish(self):
        with self.open_state() as state, state.lock():
            with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "exclusive custody"):
                h.generation._publish(state, self.store.selection(), ("retired", self.store.record))
        self.assertFalse(self.leaf("retired").exists())

    def test_wrong_authority_type(self):
        self.mock(h.generation, "PROTECTED", self.store)
        self.blocked("transition unavailable")


if __name__ == "__main__":
    h.Signed = Durable
    h.signed(protected_factory=factory)
    r.build.require(h.generation.PROTECTED is None, "protected registration leaked")
    r.check_tree()
