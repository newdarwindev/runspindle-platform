"""Private child of layout_v2. Never import or invoke a live dispatcher."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import fcntl
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import layout_v2 as layout
import replay as r
from build import require, sha

require(r.ROOT.parent == layout.ROOT and os.environ.get("HOME") == str(r.ROOT)
        and os.environ.get("TMPDIR") == str(r.ROOT), "not an isolated replay child")
REPORT = json.loads(layout.REVIEW.read_bytes())
r.build.LOCK["v2"] = REPORT["archive_sha256"]
r.check_tree()
HANDOFF = sys.argv[1:] == ["v2", "handoff"]


def offline(event, args):
    # Only the separate handoff fixture has a complete, disposable Git tree.
    if (HANDOFF and event == "subprocess.Popen" and args[0] == "git"
            and r.SUPPORT == r.ROOT / "successor" and args[2:] == (None, None)
            and args[1] in (["git", "-C", str(r.SUPPORT), "rev-parse", "HEAD"],
                            ["git", "-C", str(r.SUPPORT), "status", "--porcelain"])):
        return
    if event in ("subprocess.Popen", "os.system", "os.fork", "socket.connect", "socket.bind"):
        raise RuntimeError("external operation in offline replay")
    if event == "open" and not isinstance(args[0], int):
        path = Path(os.fsdecode(args[0])).absolute()
        if not path.is_relative_to(r.ROOT):
            require(not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)
                    and (path.is_relative_to(HERE) or path.is_relative_to("/usr/lib")),
                    f"outside fixture: {path}")


sys.addaudithook(offline)


def run_cases(cls):
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(cls)
    require(unittest.TextTestRunner().run(suite).wasSuccessful(), "layout replay failed")


def ledger_digest(state):
    return sha("\n".join(state.db.iterdump()).encode()).encode()


class Reversion(unittest.TestCase):
    def test_original_support_reopens_all_committed_claims(self):
        from runner_fleet.state import State
        self.assertEqual(sha((r.SUPPORT / r.build.STATE).read_bytes()), layout.SUPPORT["state"])
        self.assertFalse(any(k.startswith("tools.core_custody_epoch4") for k in sys.modules))
        state = State(r.ROOT / "cohort/state")
        self.addCleanup(state.db.close)
        self.assertFalse(state.active())
        self.assertEqual(len(state.all_resources()), 13)
        self.assertEqual(state.db.execute(
            "SELECT count(*) FROM control WHERE key LIKE 'ordinary-core-retry-v2:%:claim:%'"
        ).fetchone()[0], 13)
        self.assertEqual(ledger_digest(state), (r.ROOT / "cohort.sha256").read_bytes())


def legacy():
    r.d, r.routes = r.bootstrap()
    run_cases(r.Replay)
    if r.ROLE != "rollback":
        sys.path.insert(0, str(r.ROOT / "tests"))
        import test_core_retry_registration_v1 as old
        from runner_fleet import state
        old.State, old.SchemaRejected = state.State, state.SchemaRejected

        class Registration(old.RegistrationTests):
            def setUp(self):
                super().setUp()
                root = Path(self.temp.name)
                self.state.image_maintenance.trusted_root = root
                image = root / "images/fixture"
                image.parent.mkdir()
                image.write_bytes(b"inert")
                self.receipt = replace(self.receipt, path=image)
                self.details["image_path"] = str(image)
                self._install_native()

        run_cases(Registration)
    else:
        run_cases(Reversion)
    r.origins()


class Reserved(Exception):
    """Stop after commit, before resource preparation, registration or boot."""


class Child:
    def __init__(self, target, args):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)
        raise AssertionError("worker passed the reservation boundary")


class Signed(unittest.TestCase):
    def mock(self, target, name, value):
        self.enterContext(patch.object(target, name, value))

    def fixture_root(self):
        if self._testMethodName == "test_all_phases_through_serial_worker":
            root = r.ROOT / "cohort"
            root.mkdir(mode=0o700)
        else:
            tmp = tempfile.TemporaryDirectory(dir=r.ROOT)
            self.addCleanup(tmp.cleanup)
            root = Path(tmp.name)
        return root

    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        root = self.fixture_root()
        self.directory = root / "state"
        self.mock(d, "ROOT", root)
        self.mock(probe, "STATE_DIRECTORY", self.directory)
        self.mock(support.State, "REQUIRE_IMAGE_MAINTENANCE", True)
        self.route = d.Route(r.REPO, 1456479093, 417698608, r.build.CORE[r.WORKFLOW])
        routes.write_text(json.dumps([vars(self.route)]))
        pins = json.loads((r.INPUTS / r.POLICY).read_bytes())["image"]
        self.assertEqual(pins["sha256"], r.IMAGE)
        self.image, self.manifest, self.certificate = generation.paths(root / "images", r.IMAGE)
        self.assertEqual(d.shared_validation_image(pins), (self.image, r.IMAGE, self.manifest))
        self.image.parent.mkdir(parents=True)
        self.image.parents[1].chmod(0o750)
        self.image.parents[2].chmod(0o750)
        self.image.parent.chmod(0o750)
        self.seal(self.image, b"inert placeholder, never a guest")
        self.seal(self.manifest, v.canonical(pins | {"candidate_path": str(self.image)}))
        self.custody(root)
        self.receipt = backend.VerifiedImageReceipt(
            self.image, r.IMAGE, backend.VerifiedImageReceipt._stamp(self.image.stat()))
        self.details = dict(image_path=str(self.image), image_sha256=r.IMAGE, run_id=r.RUN,
                            workflow_id=self.route.workflow_id, memory_limit_bytes=7 << 30)
        self.clock = 1000
        self.release = REPORT["archive_sha256"]
        self.scope = v.FIXED | self.pins() | {"expires_unix": 5000}
        self.raw = v.canonical(v.HEADER | dict(scope=self.scope, release_sha256=self.release))
        self.keys = {k: Ed25519PrivateKey.generate() for k in sig.PURPOSES}
        self.trust = {}
        for role, key in self.keys.items():
            public = key.public_key().public_bytes_raw()
            self.trust[role] = sig.Pin(role, "fixture-" + role, public, sha(public), False)
        rs = sig.issue_release(self.trust[sig.RELEASE], self.keys[sig.RELEASE].sign,
                               self.release, 6000, self.clock)
        gs = sig.issue_grant(self.trust[sig.GRANT], self.keys[sig.GRANT].sign,
                             self.raw, self.release, self.trust[sig.RELEASE], rs, self.clock)
        self.envelopes = {(sig.GRANT, None): gs, (sig.RELEASE, None): rs}
        repo = dict(id=1456479093, full_name=r.REPO, private=False)
        self.run_row = dict(id=r.RUN, workflow_id=417698608, head_sha=r.HEAD, head_branch=r.BRANCH,
                            path=r.WORKFLOW, event="push", status="in_progress", run_attempt=2,
                            conclusion=None, updated_at="fixture", actor=dict(id=d.OWNER),
                            triggering_actor=dict(id=d.OWNER), repository=repo, head_repository=repo)
        self.rows = {}
        for key in ("auth_2", *[k for k in v.GRAPH if not v.GRAPH[k] and k != "auth_2"]):
            self.add(key)
        self.trace, self.reads, self.admissions, self.manager_locks = [], [], [], []
        self.archives = {}
        self.removed = True
        self.cancel = False
        self.worker_fixtures()
        self.issue()

    def add(self, key):
        self.rows[key] = r.job(key) | dict(id=5000 + len(self.rows), run_attempt=2,
            labels=[f"runspindle-strix-direct-{r.RUN}-2-{key}"], runner_id=None, runner_name=None,
            started_at=None, completed_at=None, conclusion=None)

    def seal(self, path, raw):
        path.write_bytes(raw)
        path.chmod(0o440)

    def bind_custody(self, root):
        cls = maintenance.ImageMaintenance
        lock, policy = root / "images/.image-maintenance.lock", root / "images/.image-maintenance.json"
        self.mock(maintenance, "LOCK_PATH", lock)
        self.mock(maintenance, "POLICY_PATH", policy)
        # Only substitute the host trust boundary and immutable filesystem flag.
        trusted = maintenance._trusted_parent
        def parent(path, base, uid, **kw):
            self.assertEqual(base, root)
            trusted(path, base, uid, include_ancestors=False)
        for mod in (maintenance, generation):
            self.mock(mod, "_trusted_parent", parent)
        self.mock(cls, "immutable_file", staticmethod(lambda path, uid, mode: path.is_relative_to(root)
                                                     and path.stat().st_mode & 0o777 == mode))
        self.m = cls(lock, policy, trusted_root=root, owner_uid=os.getuid(), group_gid=os.getgid())
        self.mock(cls, "production", staticmethod(lambda: self.m))
        return lock, policy

    def custody(self, root):
        lock, policy = self.bind_custody(root)
        lock.write_bytes(maintenance.LOCK_BYTES_PREFIX + b"1"*32 + b"\n")
        lock.chmod(0o660)
        st = lock.stat()
        external = (maintenance.source_fingerprints()["archive_overlays"]
                    if r.SUPPORT == r.ROOT / "successor" else "b"*64)
        self.policy = dict(protocol=maintenance.PROTOCOL, version=maintenance.VERSION, lock_path=str(lock),
            lock_identity=dict(device=st.st_dev, inode=st.st_ino, uid=st.st_uid, gid=st.st_gid,
                               mode=0o660, sha256=sha(lock.read_bytes())),
            external_participants={key: external for key in maintenance.EXTERNAL_PARTICIPANTS},
            source_participants=maintenance.source_fingerprints() | {"dispatcher": sha(Path(d.__file__).read_bytes())})
        self.seal(policy, generation.canonical(self.policy))
        self.qualify()

    def qualify(self):
        with self.m.locked(exclusive=False, participant="state"):
            cert = generation.certificate(self.m, self.image, self.manifest, r.IMAGE, generation.freeze_legacy([]))
            self.seal(self.certificate, generation.canonical(cert))

    def pins(self):
        return dict(image=r.IMAGE, candidate_policy=sha(self.m.policy_path.read_bytes()),
                    original_receipt=sha(self.certificate.read_bytes()),
                    active_selector=sha(routes.read_bytes()))

    def get(self, method, path):
        self.assertEqual(method, "GET")
        prefix = "/repos/" + r.REPO
        base = f"{prefix}/actions/runs/{r.RUN}"
        if path in (base, base + "/attempts/2"):
            return deepcopy(self.run_row)
        for page in (1, 2):
            if path == base + f"/attempts/2/jobs?per_page=100&page={page}":
                return dict(total_count=len(self.rows), jobs=deepcopy(list(self.rows.values())) if page == 1 else [])
        for name in r.build.CORE:
            if path == f"{prefix}/contents/{name}?ref={r.HEAD}":
                return r.content(name)
        self.fail(path)

    def source(self, role):
        def custody(state, scope, resources):
            state.require_serial_owner()
            self.assertEqual(state.db.in_transaction, role == "reservation")
            self.reads.append(role)
            self.assertEqual(self.m.held_policy(), self.policy)
            return self.pins()
        def release(host):
            self.assertEqual(host, v.HOST)
            r.check_tree()
            return sha(r.ARCHIVE.read_bytes())
        def read_signature(kind, name):
            return self.envelopes.get((kind, name), sig.ABSENT if role == "issuer" else None)
        return v.Source(lambda: self.raw, lambda k: self.trust[k], read_signature, release,
                        lambda *args: self.get(*args), custody, lambda key: self.archives.get(key),
                        lambda *_: self.removed, lambda _: True, lambda: self.clock)

    def issue(self):
        registration = v.Registration(self.source("issuer"), self.source("issuer"), self.receipt,
                                      sha(self.raw), self.release)
        with self.open_state() as state:
            envelopes = sig.issue_jobs(registration, state, self.details,
                                       self.trust[sig.JOB], self.keys[sig.JOB].sign)
        self.envelopes.update({(sig.JOB, name): data for name, data in envelopes.items()})

    @contextmanager
    def open_state(self):
        state = support.State(self.directory)
        try:
            yield state
        finally:
            state.db.close()

    def provider(self, receipt):
        self.assertIs(receipt, self.receipt)
        return v.Registration(self.source("worker"), self.source("reservation"), receipt,
                              sha(self.raw), self.release)

    def worker_fixtures(self):
        active[:] = [self]
        self.addCleanup(active.clear)
        self.mock(d.socket, "gethostname", lambda: "kali-strix1")
        def support_git(args, **kw):
            self.assertEqual(args[:3], ["git", "-C", str(r.SUPPORT)])
            self.assertIn(args[3:], (["rev-parse", "HEAD"], ["status", "--porcelain"]))
            return d.SUPPORT_SHA if args[3] == "rev-parse" else ""
        if r.SUPPORT == r.TREE / "support":
            self.mock(d.subprocess, "check_output", support_git)
        for flag in ("third_ordinary_slot_enabled", "light_slot_enabled", "mixed_slots_enabled"):
            self.mock(d, flag, lambda: False)
        for name in ("manager_stopped", "validate_state_directory", "verify_host_lifetime_policy"):
            self.mock(probe, name, lambda *a: None)
        self.mock(d, "get_context", lambda _: SimpleNamespace(Process=Child, Event=Event))
        self.mock(d, "api", self.get)
        self.mock(d, "reconcile_stopped_direct", lambda *a, **kw: set())
        self.mock(d, "verify_owned_runners", lambda *a: None)
        self.mock(host_helper, "verify_network", lambda: None)
        self.mock(backend, "helper", lambda *a: self.fail("host operation"))
        self.mock(d, "admission_budget", lambda *a, **kw: (dict.fromkeys(
            ("pool_free", "filesystem_free", "available_memory"), 100*d.GIB), 0))
        def read_manifest(path):
            self.assertEqual(path, self.manifest)
            return path.read_bytes()
        self.mock(d, "read_trusted_validation_manifest", read_manifest)
        self.mock(backend.VerifiedImageReceipt, "verify", staticmethod(self.verify_image))
        check = backend.VerifiedImageReceipt.check_identity
        self.mock(backend.VerifiedImageReceipt, "check_identity",
                  lambda receipt: check(replace(receipt, test_only=True)))
        real_flock = fcntl.flock
        def track(fd, mode):
            if mode == fcntl.LOCK_EX | fcntl.LOCK_NB:
                self.assertEqual(self.m.held_policy(), self.policy)
                self.manager_locks.append(fd)
            return real_flock(fd, mode)
        self.mock(fcntl, "flock", track)
        verify = generation.verify_admission
        def admit(m, rows, path, digest):
            self.admissions.append((m.held_policy(), path, digest))
            return verify(m, rows, path, digest)
        self.mock(generation, "verify_admission", admit)
        reserve = d.reserve_direct_job
        def boundary(state, *args, **kw):
            r.origins()
            self.assertIs(type(state), support.State)
            self.assertIs(type(state), probe.State)
            self.assertIs(support.ImageMaintenance, maintenance.ImageMaintenance)
            self.assertIsNot(backend, support_backend)
            self.assertIsNot(maintenance, installed)
            self.assertEqual(Path(type(state).reserve.__code__.co_filename), r.SUPPORT / r.build.STATE)
            self.assertEqual(Path(type(state).transaction.__wrapped__.__code__.co_filename), r.SUPPORT / r.build.STATE)
            self.assertEqual(Path(probe.Backend.__init__.__code__.co_filename), r.SUPPORT / "tools/runner_fleet/backend.py")
            state.require_serial_owner()
            def trace(sql):
                self.trace.append(sql)
                if self.cancel and sql.startswith("INSERT INTO control"):
                    self.run_row.update(status="completed", conclusion="cancelled")
            state.db.set_trace_callback(trace)
            self.saved = reserve(state, *args, **kw)
            raise Reserved
        self.mock(d, "reserve_direct_job", boundary)

    def verify_image(self, path, digest):
        self.assertEqual((path, digest), (self.image, r.IMAGE))
        return self.receipt

    def dispatch(self, name="auth_2"):
        self.trace.clear()
        self.reads.clear()
        self.admissions.clear()
        self.manager_locks.clear()
        d.run_parallel(routes, [self.route], (0, r.RUN, self.rows[name]["id"]), Event())
        self.fail("worker returned without reaching boundary")

    def success(self, name="auth_2"):
        with self.assertRaises(Reserved):
            self.dispatch(name)
        self.assertEqual(self.reads, ["worker", "reservation", "reservation"])
        self.assertEqual(len(self.manager_locks), 1)
        self.assertEqual(self.admissions, [(self.policy, self.image, r.IMAGE)]*2)
        self.assertEqual(self.trace.count("BEGIN IMMEDIATE"), 1)
        self.assertEqual(self.trace.count("COMMIT"), 1)
        statements = [q.split()[2].split("(")[0] for q in self.trace if q.startswith("INSERT INTO ")]
        self.assertEqual(statements[-2:], ["resources", "events"])
        self.assertEqual(set(statements[:-2]), {"control"})
        details = self.saved["details"]
        self.assertEqual(details["memory_limit_bytes"], 7 << 30)
        self.assertIsNone(details["direct_batch"])
        self.assertEqual(details["image_reference_v1"], self.m.image_reference(self.image, r.IMAGE))
        claim = details["ordinary_core_retry_v2"]
        self.assertEqual(claim["signature_sha256"], sha(self.envelopes[sig.JOB, name]))
        with self.open_state() as state:
            self.assertEqual(state.get(v.ATTEMPT + ":claim:" + name), claim)
            self.assertEqual(state.active(), [self.saved])

    def empty(self):
        with self.open_state() as state:
            for table in ("control", "resources", "events"):
                self.assertEqual(state.db.execute("SELECT count(*) FROM "+table).fetchone()[0], 0)

    def finish(self, name):
        self.success(name)
        row = self.rows[name]
        resource = self.saved["id"]
        row.update(status="completed", conclusion="success", runner_name=self.saved["runner_name"],
                   runner_id=row["id"] + 100)
        serial = dict(identity=[1, 2, 3], sha256=sha(v.canonical(row)))
        self.archives[resource] = dict(resource=resource, serial=serial)
        steps = dict(guest_stop="verified", guest_payload_disposal="verified",
                     runner_registration_removal="verified")
        cleanup = dict(schema_version=2, status="verified", logs_and_evidence="preserved", steps=steps)
        report = dict(resource=resource, job_name=row["name"], job=row,
                      workflow_blob=self.scope["workflow_blob"], cleanup="verified",
                      cleanup_errors=[], cleanup_outcome=cleanup)
        with self.open_state() as state, state.lock():
            state.update(self.saved, "destroyed", runner_id=row["runner_id"], pilot_result=report,
                         retention_custody_verified=True, guest_payload_disposal_complete=True,
                         image_retained_dependencies_v1=[],
                         guest_payload_disposal={"files": {"serial.log": serial["identity"]},
                                                 "serial_sha256": serial["sha256"]})

    def run_cohort(self):
        self.assertEqual(len(self.rows), 11)
        for name in list(self.rows):
            self.finish(name)
        for name in ("mutation_2", "strix-linux-x64"):
            self.add(name)
            with self.assertRaises(Rejected):
                self.dispatch(name)
            self.issue()
            self.finish(name)

    def test_all_phases_through_serial_worker(self):
        self.run_cohort()
        with self.open_state() as state:
            r.build.put(r.ROOT, "cohort.sha256", ledger_digest(state))
            resources = state.all_resources()
            self.assertEqual(len(resources), 13)
            self.assertEqual({row["slot"] for row in resources}, {0})
            for row in resources:
                self.assertEqual(row["details"]["image_reference_v1"]["state"], "released")
                self.assertEqual(row["phase"], "destroyed")

    def test_unconfirmed_runner_removal(self):
        self.finish("auth_2")
        self.removed = False
        with self.assertRaisesRegex(Rejected, "runner removal"):
            self.dispatch("auth_1")
        with self.open_state() as state:
            self.assertEqual(len(state.all_resources()), 1)
            self.assertIsNone(state.get(v.ATTEMPT + ":claim:auth_1"))

    def test_missing_manager_ownership(self):
        with self.open_state() as state, self.m.locked(exclusive=False, participant="state"):
            with self.assertRaisesRegex(support.SchemaRejected, "manager lock"):
                self.provider(self.receipt).reserve(state, self.rows["auth_2"], self.details)
        self.empty()

    def test_too_little_remaining_lifetime(self):
        self.clock = 4101
        with self.assertRaisesRegex(Rejected, "ordinary job lifetime"):
            self.dispatch()
        self.empty()

    def test_changed_eight_pin_manifest(self):
        value = json.loads(self.manifest.read_bytes())
        value["controller_sha256"] = "0"*64
        self.manifest.unlink()
        self.seal(self.manifest, v.canonical(value))
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch()
        self.assertIn("sealed image manifest differs", str(stopped.exception.__cause__))
        self.empty()

    def test_serial_signed_commit(self):
        self.success()

    def test_stale_grant(self):
        self.clock = 5000
        with self.assertRaisesRegex(Rejected, "expired"):
            self.dispatch()
        self.empty()

    def test_wrong_custody_policy(self):
        self.policy["source_participants"]["state"] = "0"*64
        self.m.policy_path.unlink()
        self.seal(self.m.policy_path, generation.canonical(self.policy))
        with self.assertRaisesRegex(maintenance.ImageMaintenanceError, "fingerprints"):
            self.dispatch()
        self.empty()

    def test_parent_writer_receipt_cannot_qualify_new_sources(self):
        previous = deepcopy(self.policy)
        previous["source_participants"].update(
            state=layout.SUPPORT["state"],
            dispatcher="00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c")
        receipt = json.loads(self.certificate.read_bytes())
        receipt["writer_policy_sha256"] = sha(generation.canonical(previous))
        self.certificate.unlink()
        self.seal(self.certificate, generation.canonical(receipt))
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch()
        error = stopped.exception.__cause__
        self.assertIn("maintenance coordination is unverified", str(error))
        self.assertIsInstance(error.__cause__, maintenance.ImageMaintenanceError)
        self.assertEqual(len(self.admissions), 1)
        self.assertFalse(self.trace)
        self.empty()

    def test_partial_publication_after_launcher(self):
        path = r.SERVICE / layout.MODULES / "core_retry_signatures_v2.py"
        original = path.read_bytes()
        path.unlink()
        try:
            with self.assertRaisesRegex(ValueError, "partial release"):
                self.dispatch()
        finally:
            r.build.put(r.TREE, str(path.relative_to(r.TREE)), original)
        self.empty()

    def test_missing_signature_no_fallback(self):
        del self.envelopes[sig.JOB, "auth_2"]
        with self.assertRaises(Rejected):
            self.dispatch()
        self.empty()

    def test_provider_none_no_fallback(self):
        self.mock(self, "provider", lambda receipt: None)
        with self.assertRaises(SystemExit) as stopped:
            self.dispatch()
        self.assertIsInstance(stopped.exception.__cause__, d.RoutingError)
        self.empty()

    def test_cancellation_rollback(self):
        self.cancel = True
        with self.assertRaisesRegex(Rejected, "fresh run"):
            self.dispatch()
        self.assertIn("ROLLBACK", self.trace)
        self.assertNotIn("COMMIT", self.trace)
        self.empty()

    def test_atomic_event_failure(self):
        def fail(*args):
            raise RuntimeError("event fault")
        self.mock(support.State, "_event", fail)
        with self.assertRaisesRegex(RuntimeError, "event fault"):
            self.dispatch()
        self.assertIn("ROLLBACK", self.trace)
        self.empty()

    def test_replay_after_restart(self):
        self.success()
        with self.open_state() as state:
            state.update(self.saved, "destroyed", retention_custody_verified=True,
                         image_retained_dependencies_v1=[])
        with self.assertRaisesRegex(Rejected, "uncertain teardown"):
            self.dispatch()
        self.assertIn("ROLLBACK", self.trace)
        with self.open_state() as state:
            self.assertEqual(len(state.all_resources()), 1)
            self.assertEqual(state.get(v.ATTEMPT + ":claim:auth_2")["job_id"], self.rows["auth_2"]["id"])

    def test_uncertain_teardown(self):
        self.success()
        with self.open_state() as state:
            state.update(self.saved, "uncertain", pilot_result={"cleanup": "uncertain"})
        with self.assertRaisesRegex(Rejected, "unsettled resource"):
            self.dispatch("auth_1")
        with self.open_state() as state:
            self.assertEqual(state.active()[0]["phase"], "uncertain")
            self.assertIsNone(state.get(v.ATTEMPT + ":claim:auth_1"))

    def test_generation_receipt_drift_in_transaction(self):
        original = self.provider
        def provider(receipt):
            self.certificate.unlink()
            self.seal(self.certificate, b"{}")
            return original(receipt)
        self.mock(self, "provider", provider)
        # Hold signed readback stable to isolate the independent generation verifier.
        pins = self.pins()
        self.mock(self, "pins", lambda: pins)
        with self.assertRaisesRegex(support.SchemaRejected, "durable image reference"):
            self.dispatch()
        self.assertIn("ROLLBACK", self.trace)
        self.empty()


active = []


def signed(**launcher_options):
    global d, routes, support, probe, maintenance, generation, backend, host_helper
    global support_backend, installed, v, sig, Rejected
    require(r.ROLE == "v2", "wrong replay package")
    sys.path.insert(0, str(r.SERVICE / "tools/strix_ordinary"))
    import launcher
    routes = r.ROOT / "direct-routes-statusline-20261205.json"
    routes.write_text("[]")
    load = importlib.import_module
    verified = launcher.verified

    def watch(path, stopping, **kw):
        global support, probe, maintenance, generation, backend, host_helper, support_backend, installed
        global v, sig, Rejected
        require(path == routes and not stopping.is_set(), "wrong watch boundary")
        # The independent fixture issuer also needs support State before the first worker.
        sys.path.insert(0, str(r.SUPPORT / "tools"))
        from runner_fleet import state as support, single_probe as probe, image_maintenance as maintenance
        from runner_fleet import ordinary_generation as generation, backend as support_backend
        from tools.runner_fleet import backend, host_helper, image_maintenance as installed
        from tools.core_custody_epoch4 import core_retry_v2 as v, core_retry_signatures_v2 as sig
        from tools.core_custody_epoch4.core_retry_evidence import EvidenceRejected as Rejected
        sys.path.remove(str(r.SUPPORT / "tools"))
        r.origins()
        run_cases(Signed)

    def intercept(name, *args):
        global d
        module = load(name, *args)
        if name == "tools.strix_pilot":
            d = module
            d.FLEET_STATE, d.SUPPORT, d.watch = r.ROOT, r.SUPPORT, watch
        return module

    with patch.object(launcher, "INSTALLED", r.TREE / "installed"), \
         patch.object(launcher, "verified", lambda p, checksum, **kw: verified(p, checksum, root_only=False)), \
         patch.object(importlib, "import_module", intercept), \
         patch.object(sys, "argv", ["launcher", "watch", str(r.SERVICE), str(routes)]):
        launcher.main(retry_v2_provider=lambda receipt: active[0].provider(receipt), **launcher_options)
    require(d.RETRY_V2_PROVIDER is None, "registration leaked")
    r.origins()


if __name__ == "__main__":
    if sys.argv[2] == "signed":
        signed()
    else:
        legacy()
    r.check_tree()
