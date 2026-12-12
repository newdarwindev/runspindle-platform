"""One fresh interpreter per operation, with public fixture evidence via pipe only."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from durable_fixture import Authority, Durable, h, original, r, sha, wire, factory
from handoff_fixture import layout, rollback

request = json.loads(sys.stdin.buffer.read(65537))
index = request["index"]
r.build.require(type(index) is int and 0 <= index < 16, "unknown disposable case")
root = r.ROOT / f"restart-{index}"


def public(pin):
    return [pin.signer, pin.public_key.hex()]


def restore(pair):
    name, raw = pair
    key = bytes.fromhex(raw)
    return h.sig.Pin(h.sig.RELEASE, name, key, sha(key), False)


class Restart(unittest.TestCase):
    def prepare(self, c):
        def create():
            root.mkdir(mode=0o700)
            return root
        c.fixture_root = create
        c.setUp()
        if request["action"] in ("activate", "retire"):
            c.advance("stage")
        if request["action"] == "retire":
            c.advance("activate")
            c.issue()
            c.run_cohort()
        a = c.store
        with c.open_state() as state:
            result = dict(ledger=h.ledger_digest(state).decode(), artifacts=c.snapshot(),
                          pins=a.pins, domain=a.domain, ledger_pin=a.ledger, key=public(a.key),
                          package=public(a.release_pin()), release=a.release_signature().decode(),
                          signatures={k: v.decode() for k, v in a.signatures.items()})
        print(json.dumps(result), flush=True)

    def reopen(self, c, data):
        self.assertEqual(root.resolve(strict=True), root)
        c.directory = root / "state"
        c.mock(h.support.State, "REQUIRE_IMAGE_MAINTENANCE", True)
        c.image, c.manifest, c.certificate = original.paths(root / "images", r.IMAGE)
        c.bind_custody(root)
        c.worker = rollback / layout.WORKER
        c.bind_original(root / "images/original.json")
        c.receipt = h.backend.VerifiedImageReceipt(
            c.image, r.IMAGE, h.backend.VerifiedImageReceipt._stamp(c.image.stat()))
        c.clock = 1000
        c.trust = {h.sig.RELEASE: restore(data["package"])}
        c.envelopes = {(h.sig.RELEASE, None): data["release"].encode()}
        c.store = a = object.__new__(Authority)
        a.case, a.pins = c, tuple(data["pins"])
        a.record, a.key = a.pins[3], restore(data["key"])
        a.ledger, a.domain = data["ledger_pin"], data["domain"]
        a.signatures = {k: v.encode() for k, v in data["signatures"].items()}
        wire(c)

    def unchanged(self, c, data):
        self.assertEqual([list(row) for row in c.snapshot()], data["artifacts"])
        with c.open_state() as state:
            self.assertEqual(h.ledger_digest(state).decode(), data["ledger"])
            count = state.db.execute("SELECT count(*) FROM control WHERE key LIKE "
                                     "'ordinary-core-retry-v2:%:claim:%'").fetchone()[0]
            self.assertEqual(count, 13 if request["action"] == "retire" else 0)
            self.assertFalse(state.active())

    def test_restart(self):
        c = Durable("test_before_stage")
        self.addCleanup(c.doCleanups)
        if request["op"] == "prepare":
            self.prepare(c)
            return
        data = request["public"]
        self.reopen(c, data)
        self.unchanged(c, data)
        action, point = request["action"], request["point"]
        g = h.generation
        with c.open_state() as state:
            if request["op"] == "advance":
                append = g._append
                def interrupted(m, name, *args):
                    if point == "before":
                        os._exit(86)
                    append(m, name, *args)
                    if (point, name) in (("between", g._ROOTS[0]), ("after", g._ROOTS[1])):
                        os._exit(86)
                with patch.object(g, "_append", interrupted):
                    g.advance(state, action)
            elif point == "between":
                for operation in (lambda: g.reconcile(state), lambda: g.advance(state, action)):
                    with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "ambiguous"):
                        operation()
            else:
                phase = {"stage": "original", "activate": "staged", "retire": "active"}[action]
                if point != "before":
                    phase = {"stage": "staged", "activate": "active", "retire": "retired"}[action]
                self.assertEqual(g.reconcile(state), phase)
                if point != "before":
                    with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "replay"):
                        g.advance(state, action)
                if phase == "retired":
                    with c.old.locked(exclusive=False, participant="dispatcher", participant_path=c.worker):
                        original.verify_admission(c.old, state.all_resources(), c.image, r.IMAGE)
                with state.lock():
                    if phase == "active":
                        self.assertEqual(g.verify_admission(c.m, state.all_resources(), c.image, r.IMAGE),
                                         h.REPORT["archive_sha256"])
                    else:
                        with self.assertRaisesRegex(h.maintenance.ImageMaintenanceError, "replay"):
                            g.verify_admission(c.m, state.all_resources(), c.image, r.IMAGE)
        self.unchanged(c, data)


if request["op"] == "denied":
    try:
        h.signed()
    except RuntimeError as exc:
        r.build.require(str(exc) == "durable ordinary admission is unconfigured"
                        and h.d.RETRY_V2_PROVIDER is None, "unexpected bootstrap refusal")
        print("unconfigured launcher refused", flush=True)
    else:
        raise AssertionError("unconfigured launch")
else:
    h.Signed = Restart
    h.signed(protected_factory=factory)
r.check_tree()
