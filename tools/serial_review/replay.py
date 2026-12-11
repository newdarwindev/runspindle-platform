"""Offline review only. Run via verify.py with a fresh interpreter per tree."""
import base64
import importlib
import io
import json
import re
from contextlib import ExitStack
from pathlib import Path
import sys
import tarfile
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build

ROOT = Path.cwd()
ROLE = sys.argv[1]
TREE = ROOT / ROLE
ARCHIVE = ROOT / (ROLE+".tar")
SERVICE = TREE / "service"
SUPPORT = TREE / "support"
INPUTS = ROOT / "inputs"
RUN = 48514187992
HEAD = build.PINS["core"]
BRANCH = "ci/core-a5-shared-lock-qualification-20261210"
REPO = "newdarwindev/runspindle-core"
WORKFLOW, POLICY = build.CORE
# Public job IDs and terminal conclusions. Queue states below are synthetic.
HISTORY = {
    "quality": (149039842011, "cancelled"), "component": (149039841502, "success"),
    "rust": (149039842276, "cancelled"), "mutation_1": (149039842016, "cancelled"),
    "mutation_3": (149039842049, "cancelled"), "mutation_4": (149039842000, "success"),
    "auth_1": (149039842055, "cancelled"), "auth_2": (149039841933, "cancelled"),
    "auth_3": (149039842096, "cancelled"), "auth_4": (149039842249, "cancelled"),
    "auth_5": (149039842208, "cancelled"), "mutation_2": (149875825984, "skipped"),
    "strix-linux-x64": (149875822611, "failure"),
}
IMAGE = "a5db32338fd6721c53e5b5078d82220c4186181a25da28b6aee726787f632cd0"


def check_tree():
    raw = ARCHIVE.read_bytes()
    build.require(build.sha(raw) == build.LOCK[ROLE], "archive mismatch")
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        files = {m.name: tar.extractfile(m).read() for m in tar}
    build.readback(TREE, files)
    return files


def bootstrap():
    # Invoke the actual companion. Substitute only disposable paths and
    # fixture ownership. Intercept watch before the first fleet operation.
    check_tree()
    sys.path.insert(0, str(SERVICE / "tools/strix_ordinary"))
    import launcher
    original = launcher.verified
    load = importlib.import_module
    routes = ROOT / "direct-routes-statusline-20261205.json"
    routes.write_text("[]")
    def intercept(name, *args):
        module = load(name, *args)
        if name == "tools.strix_pilot":
            module.FLEET_STATE = ROOT
            module.SUPPORT = SUPPORT
            module.watch = lambda path, *a, **kw: module
        return module
    with patch.object(launcher, "INSTALLED", TREE / "installed"), \
         patch.object(launcher, "verified", lambda p, d, **kw: original(p, d, root_only=False)), \
         patch.object(importlib, "import_module", intercept), \
         patch.object(sys, "argv", ["launcher", "watch", str(SERVICE), str(routes)]):
        return launcher.main(), routes


def job(key, status="queued"):
    return dict(id=HISTORY[key][0], name="validation / "+key, head_sha=HEAD, run_id=RUN,
                head_branch=BRANCH, run_attempt=1, status=status,
                labels=[f"runspindle-strix-direct-{RUN}-1-{key}"])


def content(name):
    raw = (INPUTS / name).read_bytes()
    return dict(type="file", path=name, size=len(raw), sha=build.CORE[name],
                encoding="base64", content=base64.b64encode(raw).decode())


def origins():
    for name, module in tuple(sys.modules.items()):
        if name in ("runner_fleet", "tools.runner_fleet"):
            root = SUPPORT if name == "runner_fleet" else SERVICE
            build.require(Path(module.__file__) == root / "tools/runner_fleet/__init__.py",
                          "package origin changed")
            continue
        if not name.startswith(("tools.", "runner_fleet.", "ordinary_")):
            continue
        if name == "tools.core_custody_epoch4":
            continue
        path = Path(module.__file__)
        if name.startswith("runner_fleet."):
            expected = SUPPORT / "tools" / (name.replace(".", "/")+".py")
        elif name.startswith("ordinary_"):
            expected = SERVICE / "tools/strix_ordinary" / (name+".py")
        elif name == "tools.runner_fleet.image_maintenance":
            expected = TREE / "installed/image_maintenance.py"
        else:
            expected = SERVICE / (name.replace(".", "/")+".py")
        if path.name == "__init__.py":
            expected = expected.with_suffix("") / "__init__.py"
        build.require(path == expected, f"unexpected import {name}: {path}")


class Replay(unittest.TestCase):
    def setUp(self):
        self.route = d.Route(REPO, 1456479093, 417698608, build.CORE[WORKFLOW])
        self.rows = [job("auth_2"), job("quality")]
        repository = dict(id=1456479093, full_name=REPO, private=False)
        self.run_row = dict(id=RUN, workflow_id=417698608, head_sha=HEAD, head_branch=BRANCH,
                            path=WORKFLOW, event="push", status="in_progress", run_attempt=1,
                            actor=dict(id=d.OWNER), triggering_actor=dict(id=d.OWNER),
                            repository=repository, head_repository=repository)
        self.workflow = content(WORKFLOW)
        self.policy = content(POLICY)
        self.pins = json.loads((INPUTS / POLICY).read_bytes())["image"]
        self.assertEqual((len(self.pins), self.pins["sha256"]), (8, IMAGE))
        for name, blob in build.CORE.items():
            raw = (INPUTS / name).read_bytes()
            self.assertEqual(build.blob_id(raw), blob)
        self.reads = 0

    def api(self, method, path):
        self.assertEqual(method, "GET")
        prefix = "/repos/"+REPO
        if path == f"{prefix}/actions/runs/{RUN}":
            return self.run_row
        if path == f"{prefix}/contents/{WORKFLOW}?ref={HEAD}":
            return self.workflow
        if path == f"{prefix}/contents/{POLICY}?ref={HEAD}":
            self.reads += 1
            return self.policy
        if path == f"{prefix}/actions/runs/{RUN}/attempts/1/jobs?per_page=100&page=1":
            return dict(jobs=self.rows, total_count=len(self.rows))
        self.fail(path)

    def queued(self):
        return d.queued_jobs(self.api, self.route, RUN, actor_ids={d.OWNER})[1]

    def test_terminal_history_is_never_admitted(self):
        self.run_row.update(status="completed", conclusion="cancelled")
        self.rows = [job(k, "completed") | {"conclusion": result}
                     for k, (_, result) in HISTORY.items()]
        with self.assertRaises(d.RoutingError):
            self.queued()

    def test_route_drift(self):
        for target, field, change in ((self.workflow, "sha", "0"*40),
                                      (self.run_row, "workflow_id", 1),
                                      (self.rows[0], "head_sha", "1"*40),
                                      (self.rows[0], "run_attempt", 2),
                                      (self.rows[0], "labels", job("mutation_2")["labels"])):
            with self.subTest(field=field), patch.dict(target, {field: change}):
                with self.assertRaises(d.RoutingError):
                    self.queued()

    def test_graph_and_image_checks(self):
        workflow = (INPUTS / WORKFLOW).read_text()
        roots = list(HISTORY)[:11]
        for key, needs in [("mutation_2", roots[6:]), ("strix-linux-x64", roots[:4]+["mutation_2"]+roots[4:6])]:
            section = re.split(r"\n  [a-z0-9_-]+:\n", workflow.split("\n  "+key+":\n")[1])[0]
            self.assertIn("needs: ["+", ".join(needs)+"]", section)
        manifest = self.pins | {"candidate_path": str(d.shared_validation_image(self.pins)[0])}
        for stage in (roots, ["mutation_2"], ["strix-linux-x64"]):
            self.rows = [job(k) for k in stage]
            self.assertEqual(self.queued(), self.rows)
            for key, row in zip(stage, self.rows):
                self.assertIn("name: "+row["name"]+"\n", workflow)
                self.assertIn("direct-{0}-{1}-"+key+"'", workflow)
                if ROLE == "rollback" and key.startswith("auth_"):
                    with self.assertRaisesRegex(d.RoutingError, "unsupported shared image"):
                        d.read_ordinary_validation_policy(self.api, self.route, row)
                    continue
                if ROLE == "candidate":
                    family = "mutation_2" if key.startswith("auth_") else key
                    self.assertEqual(d.ordinary_image_contract_job(self.route, row["name"]), "validation / "+family)
                self.assertEqual(d.require_ordinary_validation_binding(
                    self.api, self.route, row, manifest, IMAGE), self.pins)
                self.assertEqual(row, job(key))

    def scan(self, blocked):
        """Model only known job-local pre-admission deferrals, never uncertain effects."""
        excluded = set()
        for _ in range(len(self.rows)):
            selected = d.next_queued_job([self.route], 0, exclude=excluded)
            if selected is None:
                return None
            if selected not in blocked:
                return selected
            excluded.add(selected)
        return None

    def test_oldest_and_bounded_exclusion(self):
        # No actual queue mutation. A blocked ID is excluded for this scan only.
        def listing(*args):
            return dict(workflow_runs=[self.run_row], total_count=1)
        with patch.object(d, "github_rate_limit_delay", return_value=0), \
             patch.object(d, "queue_listing_api", listing), patch.object(d, "discovery_api", self.api):
            first = d.next_queued_job([self.route], 0)
            self.assertEqual(first, (0, RUN, HISTORY["auth_2"][0]))
            self.assertEqual(d.next_queued_job([self.route], 0), first)
            if ROLE == "rollback":
                with self.assertRaises(d.RoutingError):
                    d.read_ordinary_validation_policy(self.api, self.route, self.rows[0])
            ready = (0, RUN, HISTORY["quality"][0])
            self.assertEqual(self.scan({first}), ready)
            self.assertIsNone(self.scan({first, ready}))
            self.assertEqual(self.scan(set()), first)
            self.assertEqual(d.read_ordinary_validation_policy(self.api, self.route, self.rows[1])[1], self.pins)

    def test_actual_serial_import_and_reservation(self):
        keys = ["quality"] if ROLE == "rollback" else [f"auth_{i}" for i in range(1, 6)]
        for key in keys:
            with self.subTest(key=key):
                self.reads = 0
                self.rows = [job(key)]
                self.drive_serial(key)

    def drive_serial(self, key):
        # The launcher has extended the service package. Let run() insert
        # support/tools itself. Never invoke an installed helper or fork.
        from tools.runner_fleet import backend, host_helper
        routes.write_text(json.dumps([vars(self.route)]))
        image = d.shared_validation_image(self.pins)[0]
        manifest = self.pins | {"candidate_path": str(image)}
        row = job(key)
        reserve = d.reserve_direct_job
        trace = []
        class Boundary(Exception):
            pass
        def stop(state, actual, details, reservation, receipt):
            origins()
            from runner_fleet import state as support_state, single_probe, image_maintenance
            self.assertIs(type(state), support_state.State)
            self.assertEqual(type(state).__module__, "runner_fleet.state")
            self.assertEqual(Path(type(state).reserve.__code__.co_filename), SUPPORT / build.STATE)
            self.assertEqual(Path(type(state).transaction.__wrapped__.__code__.co_filename), SUPPORT / build.STATE)
            self.assertEqual(Path(backend.__file__), SERVICE / "tools/runner_fleet/backend.py")
            self.assertEqual(Path(single_probe.Backend.__init__.__code__.co_filename),
                             SUPPORT / "tools/runner_fleet/backend.py")
            fingerprints = image_maintenance.source_fingerprints()
            self.assertEqual(fingerprints["state"], build.sha((SUPPORT / build.STATE).read_bytes()))
            self.assertEqual(fingerprints["backend"], build.sha((SUPPORT / "tools/runner_fleet/backend.py").read_bytes()))
            self.assertIs(type(state), single_probe.State)
            self.assertIs(d.fleet_backend, backend)
            self.assertIs(support_state.ImageMaintenance, image_maintenance.ImageMaintenance)
            self.assertEqual(actual, row | {"repository": "runspindle-core"})
            self.assertEqual(reservation, {})
            state.db.set_trace_callback(trace.append)
            # Real durable image reference, using an inert local file.
            scratch = ROOT / "inert.qcow2"
            scratch.write_bytes(b"inert")
            saved = reserve(state, actual, details | {"image_path": str(scratch)}, reservation, receipt)
            self.assertEqual(saved["details"]["image_reference_v1"]["sha256"], IMAGE)
            self.assertNotIn("ordinary_core_retry_v1", saved["details"])
            raise Boundary
        original_import = __import__
        def observe(name, *a, **kw):
            module = original_import(name, *a, **kw)
            if name == "runner_fleet.single_probe":
                probe = sys.modules[name]
                probe.STATE_DIRECTORY = Path(tmp)
                for attr in ("manager_stopped", "verify_host_lifetime_policy", "validate_state_directory"):
                    setattr(probe, attr, lambda *args: None)
            return module
        class Child:
            def __init__(self, target, args):
                self.target, self.args = target, args
            def start(self):
                self.target(*self.args)
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            for name, value in dict(third_ordinary_slot_enabled=lambda: False, light_slot_enabled=lambda: False,
                    mixed_slots_enabled=lambda: False, api=self.api, verify_owned_runners=lambda *a: None,
                    reconcile_stopped_direct=lambda *a, **kw: set(),
                    admission_budget=lambda *a, **kw: (dict.fromkeys(
                        ("pool_free", "filesystem_free", "available_memory"), 100*d.GIB), 0),
                    read_trusted_validation_manifest=lambda *a: json.dumps(manifest).encode(),
                    require_root_image_maintenance_coordination=lambda *a: None,
                    get_context=lambda _: SimpleNamespace(Event=Event, Process=Child),
                    reserve_direct_job=stop).items():
                stack.enter_context(patch.object(d, name, value))
            stack.enter_context(patch("builtins.__import__", observe))
            stack.enter_context(patch.object(d.socket, "gethostname", return_value="kali-strix1"))
            stack.enter_context(patch.object(d.subprocess, "check_output", side_effect=[d.SUPPORT_SHA, ""]))
            stack.enter_context(patch.object(host_helper, "verify_network"))
            stack.enter_context(patch.object(backend, "helper"))
            stack.enter_context(patch.object(backend.VerifiedImageReceipt, "verify"))
            with self.assertRaises(Boundary):
                d.run_parallel(routes, [self.route], (0, RUN, row["id"]), Event())
        self.assertEqual(self.reads, 2)
        self.assertEqual(trace[0], "BEGIN IMMEDIATE")
        self.assertIn("COMMIT", trace)
        self.assertTrue(any(q.startswith("INSERT INTO resources") for q in trace))
        self.assertTrue(any(q.startswith("INSERT INTO events") for q in trace))


    def test_wrong_image_and_pin_drift(self):
        row = job("quality" if ROLE == "rollback" else "auth_2")
        image, _, _ = d.shared_validation_image(self.pins)
        manifest = self.pins | {"candidate_path": str(image)}
        with patch.object(d.fleet_backend.VerifiedImageReceipt, "verify") as verify:
            with self.assertRaises(d.RoutingError):
                d.preflight_shared_validation_image(self.api, self.route, row, manifest,
                                                    image, "0"*64, self.pins)
            with self.assertRaises(d.RoutingError):
                d.preflight_shared_validation_image(self.api, self.route, row, manifest,
                    image, IMAGE, self.pins | {"controller_sha256": "0"*64})
            verify.assert_not_called()

    def test_first_failure_survives_physical_recovery(self):
        from runner_fleet.state import State
        row = job("component") | {"repository": "runspindle-core"}
        first = dict(cleanup="uncertain", cleanup_errors=["payload disposal: RuntimeError"])
        with tempfile.TemporaryDirectory() as tmp:
            state = State(tmp)
            image = Path(tmp) / "inert.qcow2"
            image.write_bytes(b"inert")
            resource = state.reserve(row, details=dict(isolated_direct_pilot=True, run_id=RUN,
                image_path=str(image), image_sha256=IMAGE,
                workflow_id=417698608, guest_payload_disposal={"serial_sha256": "1"*64}))
            # Supply a synthetic historical identity without touching any host paths.
            state.update(resource, "uncertain", pilot_result=first)
            resource, = state.active()
            helper = lambda *_: dict(resource_id=resource["id"], ActiveState="inactive", MainPID=0)
            with patch.object(Path, "exists", return_value=False), \
                 patch.object(d, "dispose_stopped_payload"), patch.object(d, "seal_retained_archive"), \
                 patch.object(d, "remove_owned_runner"):
                d.reconcile_stopped_resource(state, d.fleet_backend, helper, resource)
            state.db.close()
            state = State(tmp)
            try:
                details = state.all_resources()[0]["details"]
                self.assertEqual(details["pilot_result"], first)
                self.assertEqual(details["direct_recovery"]["job_id"], row["id"])
                events = [(k, json.loads(v)) for k, v in state.db.execute(
                    "SELECT kind, details FROM events ORDER BY id")]
                self.assertEqual(events[1], ("uncertain", {"pilot_result": first}))
                self.assertEqual(events[2][0], "destroyed")
                self.assertNotIn("pilot_result", events[2][1])
            finally:
                state.db.close()

    def test_module_drift_and_partial_release(self):
        files = check_tree()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build.unpack(ARCHIVE.read_bytes(), ROLE, root)
            state = root / "support" / build.STATE
            state.unlink()
            with self.assertRaises(ValueError):
                build.readback(root, files)
            build.put(root, "support/"+build.STATE, files["service/"+build.STATE])
            with self.assertRaises(ValueError):
                build.readback(root, files)
            with self.assertRaises(ValueError):
                build.unpack(ARCHIVE.read_bytes()[:-512], ROLE, root)
        from runner_fleet import state
        with patch.object(state, "__file__", str(SERVICE / build.STATE)):
            with self.assertRaises(ValueError):
                origins()


def prior_tests():
    sys.path.insert(0, str(ROOT / "tests"))
    from runner_fleet import state
    import test_core_retry_registration_v1 as registration
    import test_core_retry_gate_v1 as gate
    # Bind the original cases to the State actually used by the serial worker.
    registration.State = gate.State = state.State
    registration.SchemaRejected = state.SchemaRejected

    class SupportRegistration(registration.RegistrationTests):
        def setUp(self):
            super().setUp()
            root = Path(self.temp.name)
            self.state.image_maintenance.trusted_root = root
            image = root / "images" / "fixture"
            image.parent.mkdir()
            image.write_bytes(b"inert")
            self.receipt = registration.VerifiedImageReceipt(image, self.f.scope.image, tuple(range(8)))
            self.details["image_path"] = str(image)
            self._install_native()

        def test_atomic_reference_and_retry(self):
            trace = []
            self.state.db.set_trace_callback(trace.append)
            saved = self.reserve()["details"]
            self.assertEqual(saved["image_reference_v1"]["sha256"], self.f.scope.image)
            self.assertEqual(saved["ordinary_core_retry_v1"]["job_id"], self.job["id"])
            self.assertEqual(trace.count("BEGIN IMMEDIATE"), 1)
            self.assertEqual(trace.count("COMMIT"), 1)
            begin, commit = trace.index("BEGIN IMMEDIATE"), trace.index("COMMIT")
            for table, count in (("control", 4), ("resources", 1), ("events", 1)):
                self.assertEqual(sum(q.startswith("INSERT INTO "+table)
                                     for q in trace[begin:commit]), count)

    loader = unittest.defaultTestLoader
    cases = loader.loadTestsFromNames(["test_core_retry_evidence", "test_core_retry_gate_v1",
        "test_core_retry_observer_v1", "test_fleet_state", "test_strix_ordinary_companion",
        "test_strix_ordinary_core_auth_image"])
    cases.addTests(loader.loadTestsFromTestCase(SupportRegistration))
    return cases


if __name__ == "__main__":
    d, routes = bootstrap()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(Replay)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    if not result.wasSuccessful():
        sys.exit(1)
    if ROLE == "candidate":
        previous = runner.run(prior_tests())
        if not previous.wasSuccessful():
            sys.exit(1)
    check_tree()
    origins()
