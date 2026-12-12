"""Ephemeral fixture signing only. No host, GitHub, service or guest access. Exercise the packaged seams."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import io
import json
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tools.core_custody_epoch4 import core_retry_signatures_v2 as sig
from tools.core_custody_epoch4 import core_retry_v2 as v
from tools.core_custody_epoch4.core_retry_evidence import EvidenceRejected, ROOTS, canonical
from tools.runner_fleet.backend import VerifiedImageReceipt
from tools.serial_review import release_v2 as release
from test_core_retry_registration_v1 import FixtureCustody


def load(archive, path):
    module = ModuleType("tools.runner_fleet.fixture" if path == release.STATE else "tools.fixture")
    module.__file__ = str(release.ROOT / path)
    exec(compile(archive.extractfile(path).read(), path, "exec"), vars(module))
    return module


RAW, INVENTORY = release.build()
with tarfile.open(fileobj=io.BytesIO(RAW)) as archive:
    pilot = load(archive, release.WORKER)
    State = load(archive, release.STATE).State


class Cases(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=release.ROOT)
        self.addCleanup(tmp.cleanup)
        self.open_state(Path(tmp.name))
        self.setup_observation(tmp.name)

    def open_state(self, directory):
        self.state = State(directory)
        self.addCleanup(self.state.db.close)
        self.backend = self.state.image_maintenance = FixtureCustody()
        self.state.image_maintenance_mode = "shared"
        self.manager = False
        lock = self.state.lock

        @contextmanager
        def ordered():
            self.assertTrue(self.backend.held)
            self.assertFalse(self.state.db.in_transaction)
            with lock():
                self.manager = True
                try:
                    yield
                finally:
                    self.manager = False

        self.state.lock = ordered

    def setup_observation(self, directory):
        self.scope = v.FIXED | dict(original_receipt="a"*64, active_selector="b"*64,
                                    candidate_policy="c"*64, expires_unix=900)
        self.release = release.sha(RAW)
        self.doc = v.HEADER | dict(scope=self.scope, release_sha256=self.release)
        self.clock = 500
        self.valid = True
        self.keys = {role: Ed25519PrivateKey.generate() for role in sig.PURPOSES}
        self.pins = {}
        for role, key in self.keys.items():
            public = key.public_key().public_bytes_raw()
            self.pins[role] = sig.Pin(role, "fixture-" + role, public, release.sha(public), False)
        self.archives = {}
        self.removed = True
        self.blocked = set()
        self.reads = []
        s = v.VerifiedScope(**self.scope)
        self.receipt = VerifiedImageReceipt(Path(directory)/"synthetic", s.image, tuple(range(8)))
        self.details = dict(image_path=str(self.receipt.path), image_sha256=s.image,
                            run_id=s.run_id, workflow_id=s.workflow_id, memory_limit_bytes=7 << 30)
        self.enterContext(patch.object(VerifiedImageReceipt, "check_identity", autospec=True))
        # The Core Git objects aren't in this Platform checkout. V1 separately tests byte hashing.
        self.enterContext(patch.object(v, "_blob", side_effect=lambda get, path, head, pin: pin))
        repo = dict(full_name=v.CORE, private=False, id=s.repository_id)
        self.run = dict(id=s.run_id, run_attempt=2, workflow_id=s.workflow_id, path=v.WORKFLOW,
                        head_sha=s.head, head_branch=s.branch, event="push", status="in_progress",
                        conclusion=None, actor=dict(id=s.actor_id), triggering_actor=dict(id=s.actor_id),
                        repository=repo, head_repository=repo.copy(), updated_at="fixture")
        self.rows = {}
        for name in ROOTS:
            self.add(name)
        self.configure()

    def add(self, name):
        n = self.run["run_attempt"]
        self.rows[name] = dict(id=1000+len(self.rows), run_id=self.run["id"], run_attempt=n,
                               head_sha=self.run["head_sha"], head_branch=self.run["head_branch"],
                               name="validation / " + name, status="queued", conclusion=None,
                               runner_id=None, runner_name=None, started_at=None, completed_at=None,
                               labels=[f"runspindle-strix-direct-{self.run['id']}-{n}-{name}"])

    def configure(self):
        self.raw = canonical(self.doc)
        self.release_signature = sig.issue_release(self.pins[sig.RELEASE],
            self.keys[sig.RELEASE].sign, self.release, 1000, self.clock)
        self.grant_signature = sig.issue_grant(self.pins[sig.GRANT], self.keys[sig.GRANT].sign,
            self.raw, self.release, self.pins[sig.RELEASE], self.release_signature, self.clock)
        self.jobs = {}
        self.reg = v.Registration(self.source(False), self.source(True), self.receipt,
                                  release.sha(self.raw), self.release)

    def issue(self):
        issuer = replace(self.reg, worker=self.source(None), reservation=self.source(None))
        self.jobs.update(sig.issue_jobs(issuer, self.state, self.details,
                                        self.pins[sig.JOB], self.keys[sig.JOB].sign))

    def source(self, reservation):
        def get(method, path):
            self.assertEqual(method, "GET")
            if "/jobs?" in path:
                return dict(total_count=len(self.rows), jobs=deepcopy(list(self.rows.values()))
                            if path.endswith("page=1") else [])
            return deepcopy(self.run)

        def custody(state, scope, resources):
            self.assertTrue(self.backend.held and self.manager)
            self.assertEqual(bool(reservation), state.db.in_transaction)
            if reservation is not None:
                self.reads.append(reservation)
            return {k: self.scope[k] for k in
                    ("image", "original_receipt", "candidate_policy", "active_selector")}

        def read_signature(role, name):
            if role == sig.RELEASE:
                return self.release_signature
            if role == sig.GRANT:
                return self.grant_signature if self.valid else None
            return self.jobs.get(name, sig.ABSENT if reservation is None else None)

        return v.Source(lambda: self.raw, lambda role: self.pins.get(role), read_signature,
                        lambda host: self.release,
                        get, custody, lambda identity: self.archives.get(identity),
                        lambda *_: self.removed, lambda row: row["id"] not in self.blocked,
                        lambda: self.clock)

    def reserve(self, logical="quality", **changes):
        self.issue()
        return self.dispatch(logical, **changes)

    def dispatch(self, logical="quality", **changes):
        job = self.rows[logical] | {"repository": v.SHORT} | changes
        return pilot.reserve_direct_job(self.state, job, self.details, {}, self.receipt,
                                        retry_v2=self.reg)

    def finish(self, name):
        resource = self.reserve(name)
        row = self.rows[name]
        row.update(status="completed", conclusion="success", runner_id=row["id"],
                   runner_name=resource["runner_name"])
        serial = dict(identity=[1, 2, 3], sha256=release.sha(canonical(row)))
        self.archives[resource["id"]] = dict(resource=resource["id"], serial=serial)
        cleanup = dict(schema_version=2, status="verified", logs_and_evidence="preserved",
                       steps=dict(guest_stop="verified", guest_payload_disposal="verified",
                                  runner_registration_removal="verified"))
        report = dict(resource=resource["id"], job_name=row["name"], job=row,
                      workflow_blob=self.scope["workflow_blob"], cleanup="verified",
                      cleanup_errors=[], cleanup_outcome=cleanup)
        self.state.update(resource, "destroyed", runner_id=row["id"], pilot_result=report,
                          retention_custody_verified=True, guest_payload_disposal_complete=True,
                          image_retained_dependencies_v1=[],
                          guest_payload_disposal={"files": {"serial.log": serial["identity"]},
                                                  "serial_sha256": serial["sha256"]})
        return resource

    def test_release_and_rollback(self):
        self.assertEqual(release.build(), (RAW, INVENTORY))
        self.assertEqual(release.MANIFEST.read_bytes(), INVENTORY)
        with tarfile.open(fileobj=io.BytesIO(RAW)) as tar:
            self.assertEqual({m.name: release.sha(tar.extractfile(m).read()) for m in tar},
                             json.loads(INVENTORY)["leaves"])
            self.assertTrue(all(m.mode == 0o444 and not m.mtime and m.isfile() for m in tar))
        for path, expected in release.INPUTS.items():
            self.assertEqual(release.sha(release.read(path)), expected)
        row = pilot.reserve_direct_job(self.state, {"repository": v.SHORT, "id": 99},
                                       self.details, {}, self.receipt)
        self.assertNotIn("ordinary_core_retry_v2", row["details"])
        self.assertEqual([], self.reads)

    def test_baseline_reopen_preserves_committed_claim(self):
        from tools.runner_fleet.state import State as Original
        from tools import strix_pilot as original_worker

        resource = self.finish("quality")
        key = v.ATTEMPT + ":claim:quality"
        claim = self.state.get(key)
        self.state.db.close()
        restored = Original(self.state.directory)
        self.addCleanup(restored.db.close)
        self.assertEqual(claim, restored.get(key))
        self.assertEqual(resource["details"]["ordinary_core_retry_v2"], claim)
        with self.assertRaises(TypeError):
            original_worker.reserve_direct_job(restored, {}, {}, {}, retry_v2=self.reg)
        self.assertEqual(claim, restored.get(key))
        self.assertFalse(restored.active())

    def test_predispatch(self):
        self.run.update(run_attempt=1, status="completed", conclusion="cancelled")
        self.rows.clear()
        for name, job in v.PRIOR.items():
            self.add(name)
            self.rows[name].update(id=job, status="completed",
                                   conclusion=v.PRIOR_RESULTS.get(name, "cancelled"))

        def check(absent):
            return self.reg.preflight(self.state, self.details, lambda path: absent)
        self.assertFalse(check(True)["authority"])
        with self.assertRaises(EvidenceRejected):
            check(False)
        self.rows["quality"]["id"] += 1
        with self.assertRaises(EvidenceRejected):
            check(True)

    def test_wrong_signed_scope(self):
        for field in v.FIXED:
            with self.subTest(field=field), patch.dict(self.scope, {field: None}):
                with self.assertRaises(EvidenceRejected):
                    self.configure()
        for field in ("graph", "host", "release_sha256", "audience", "request", "version"):
            with self.subTest(field=field), patch.dict(self.doc, {field: None}):
                with self.assertRaises(EvidenceRejected):
                    self.configure()
        self.assertFalse(self.reads)

    def test_missing_expired_unauthenticated(self):
        self.raw = None
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.configure()
        self.valid = False
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.valid = True
        self.clock = 900
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.assertFalse(self.reads)

    def test_wrong_readback_and_dispatch(self):
        for field in ("actor", "triggering_actor", "repository", "head_repository"):
            with patch.dict(self.run[field], id=1), self.assertRaises(EvidenceRejected):
                self.reserve()
        for change in (dict(run_attempt=1), dict(repository="shadow"), dict(name="wrong"),
                       dict(labels=[]), dict(head_sha="0"*40)):
            with self.assertRaises(EvidenceRejected):
                self.reserve(**change)
        for job in (v.PRIOR["auth_2"], self.rows["rust"]["id"]):
            with patch.dict(self.rows["quality"], id=job), self.assertRaises(EvidenceRejected):
                self.reserve()
        self.assertFalse(self.state.active())

    def test_staggered_entire_serial_attempt(self):
        self.blocked = {self.rows[k]["id"] for k in ROOTS if not k.startswith("auth")}
        for i in range(1, 6):
            self.finish(f"auth_{i}")
        self.add("mutation_2")
        self.finish("mutation_2")
        self.blocked.clear()
        for name in ROOTS:
            if not name.startswith("auth"):
                self.finish(name)
        self.add("strix-linux-x64")
        row = self.finish("strix-linux-x64")
        self.assertEqual(row["details"]["ordinary_core_retry_v2"]["logical_name"], "strix-linux-x64")
        self.assertEqual([False, True, True]*13, self.reads)
        self.assertEqual(13, self.state.db.execute("SELECT count(*) FROM resources").fetchone()[0])

    def test_early_dependencies_and_uncertain_teardown(self):
        for name in ("mutation_2", "strix-linux-x64"):
            self.add(name)
            with self.assertRaises(EvidenceRejected):
                self.reserve(name)
            del self.rows[name]
        self.finish("quality")
        self.removed = False
        with self.assertRaises(EvidenceRejected):
            self.reserve("component")
        self.removed = True
        self.archives.clear()
        with self.assertRaises(EvidenceRejected):
            self.reserve("component")

    def test_binding_replay_and_remap(self):
        queued = self.rows["quality"].copy()
        self.finish("quality")
        with patch.dict(self.rows["rust"], id=9000), self.assertRaises(EvidenceRejected):
            self.reserve("component")
        self.state.db.close()
        self.open_state(self.state.directory)
        self.rows["quality"] = queued
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.assertFalse(self.state.active())

    def test_replacement_grant_and_drifted_teardown(self):
        self.finish("quality")
        self.finish("component")
        with patch.dict(self.scope, expires_unix=901):
            self.configure()
            with self.assertRaisesRegex(EvidenceRejected, "already bound"):
                self.reserve("rust")
        self.configure()
        self.assertFalse(self.state.active())
        first = self.state.db.execute("SELECT * FROM resources WHERE requested_job=1000").fetchone()
        # Even agreement between modified archive and disposal no longer matches the prior read.
        self.archives[first["id"]]["serial"]["sha256"] = "d"*64
        disposal = json.loads(first["details"])["guest_payload_disposal"]
        disposal["serial_sha256"] = "d"*64
        self.state.update(first, "destroyed", guest_payload_disposal=disposal)
        with self.assertRaisesRegex(EvidenceRejected, "teardown changed"):
            self.reserve("rust")

    def test_expiry_after_claim_rolls_back(self):
        clock = iter((500, 500, 500, 500, 500, 500, 900))
        self.reg = replace(self.reg, reservation=replace(self.reg.reservation, now=clock.__next__))
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.assertFalse(self.state.active())
        self.assertIsNone(self.state.get(v.ATTEMPT))

    def test_reject_mixed_route_wrong_image_and_custody(self):
        with self.assertRaises(pilot.RoutingError):
            pilot.reserve_direct_job(self.state, {}, self.details, {}, self.receipt,
                                     custody_proof=object(), retry_v2=self.reg)
        for change in (dict(image_sha256="f"*64), dict(direct_batch=2), dict(memory_limit_bytes=1)):
            with patch.dict(self.details, change), self.assertRaises(EvidenceRejected):
                self.reserve()
        self.state.image_maintenance_mode = "exclusive"
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.state.image_maintenance_mode = "shared"
        self.reg = replace(self.reg, reservation=replace(self.reg.reservation, custody=lambda *_: {}))
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.assertFalse(self.state.active())

    def test_dependency_short_by_one_and_delayed_id_disappearance(self):
        self.blocked = {self.rows[k]["id"] for k in ROOTS if not k.startswith("auth")}
        for i in range(1, 5):
            self.finish(f"auth_{i}")
        self.add("mutation_2")
        with self.assertRaisesRegex(EvidenceRejected, "dependency"):
            self.reserve("auth_5")
        self.rows["mutation_2"]["status"] = "waiting"
        self.finish("auth_5")
        delayed = self.rows.pop("mutation_2")
        self.blocked.clear()
        with self.assertRaisesRegex(EvidenceRejected, "disappeared"):
            self.reserve("quality")
        delayed["status"] = "queued"
        self.rows["mutation_2"] = delayed
        for name in ROOTS:
            if not name.startswith("auth"):
                self.finish(name)
        self.add("strix-linux-x64")
        with self.assertRaisesRegex(EvidenceRejected, "dependency"):
            self.reserve("mutation_2")

    def test_rollback_and_capacity(self):
        with patch.object(State, "_event", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.reserve()
        for table in ("control", "resources", "events"):
            self.assertEqual(0, self.state.db.execute("SELECT count(*) FROM " + table).fetchone()[0])
        self.reserve()
        with self.assertRaises(EvidenceRejected):
            self.reserve("component")
        self.assertFalse(self.backend.held or self.manager or self.state.db.in_transaction)

    def test_independent_release_and_roster(self):
        source = self.reg.reservation
        self.reg = replace(self.reg, reservation=self.reg.worker)
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.reg = replace(self.reg, reservation=replace(source, read_release=lambda _: "0"*64))
        with self.assertRaises(EvidenceRejected):
            self.reserve()

        def drift(*args):
            got = source.get(*args)
            if got.get("jobs"):
                got["jobs"][-1]["id"] += 1
            return got
        self.reg = replace(self.reg, reservation=replace(source, get=drift))
        with self.assertRaises(EvidenceRejected):
            self.reserve()
        self.assertFalse(self.state.active())

    def test_starvation_scan_resets_and_uncertainty_stops(self):
        rows = list(self.rows.values())
        rows[6]["id"] = 1
        self.blocked.add(1)
        self.assertIs(rows[0], v.select(rows, lambda r: r["id"] != 1))
        self.finish("quality")
        self.blocked.clear()
        self.finish("auth_1")
        rows = list(self.rows.values())[1:]
        first = self.rows["component"]
        self.assertIsNone(v.select(rows, lambda r: False))
        self.assertIs(first, v.select(rows, lambda r: True))
        with self.assertRaises(EvidenceRejected):
            v.select(rows, lambda r: None)
