"""Exact-owner scope and durable one-attempt controls, with local fixtures."""
import os
from pathlib import Path
import tempfile
import unittest
import sys
from types import SimpleNamespace
from unittest.mock import patch

from tools import strix_core_one_job as m


def approved():
    closure = [*("core-auth2-one-job/worker/tools/" + n for n in
                 ("strix_pilot.py", "strix_core_custody_launcher.py")),
               *("tools/runner_fleet/" + n for n in ("custody_coexistence.py", "custody_transition_issuer.py")),
               *("custody-v2/" + n for n in ("custody_transition.py", "custody_transition_gate.py", "state.py")),
                "core-auth2-one-job/strix_core_one_job.py", "core-auth2-one-job/review-2/strix_core_one_job.py"]
    return dict(version=1, scope=dict(m.SCOPE), repository_id=90,
                issuer_request_sha256="f"*64, activation_sha256="a"*64, selector_sha256="b"*64,
                image_sha256="c"*64, source_closure=({str(m.OPT / n): "d"*64 for n in closure} |
                   {str(m.ARCHIVE_WIRE): m.ARCHIVE_WIRE_SHA,
                    str(m.ARCHIVE_CHECKER): m.ARCHIVE_CHECKER_SHA,
                    str(m.V1_COPY): m.V1_DISPATCHER_SHA,
                    str(m.EMPTY_PACKAGE): m.EMPTY_PACKAGE_SHA256}))


class BoundOneJobTests(unittest.TestCase):
    def test_scope_drift(self):
        data = approved()
        self.assertEqual(m.parse_plan(m.canon(data)), data)
        for k in m.SCOPE:
            with self.subTest(field=k), self.assertRaisesRegex(m.Refused, "scope changed"):
                m.parse_plan(m.canon(data | {"scope": dict(m.SCOPE) | {k: None}}))
        with self.assertRaisesRegex(m.Refused, "closure"):
            m.parse_plan(m.canon(data | {"source_closure": {}}))
        with self.assertRaisesRegex(m.Refused, "archive or legacy evidence pin changed"):
            changed = data["source_closure"] | {str(m.ARCHIVE_WIRE): "0"*64}
            m.parse_plan(m.canon(data | {"source_closure": changed}))

    def test_state_drift_never_reaches_worker(self):
        scope = m.SCOPE
        run = dict(id=scope["run_id"], run_attempt=1, head_sha=scope["head_sha"],
                   workflow_id=scope["workflow_id"], head_branch=scope["head_branch"], event="push",
                   repository=dict(id=90, full_name=scope["repository"]))
        job = dict(id=scope["job_id"], name=scope["name"], run_id=scope["run_id"], run_attempt=1,
                   head_sha=scope["head_sha"], status="queued", runner_id=None)
        m.require_queued(approved(), run, job, scope["workflow_blob"])
        for patch in ({"run_attempt": 2}, {"head_sha": "0"*40}, {"status": "in_progress"}, {"runner_id": 9}):
            with self.subTest(patch=patch), self.assertRaises(m.Refused):
                m.require_queued(approved(), run, job | patch, scope["workflow_blob"])
        with self.assertRaises(m.Refused):
            m.require_queued(approved(), run, job, "0"*40)

    def test_fixed_no_replace_claim_and_competing_supervisor(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with m.supervisor_lock(root):
                with self.assertRaises(BlockingIOError), m.supervisor_lock(root):
                    self.fail("parallel supervisor accepted")
                proof = m.claim_once(root, "a"*64)
                with self.assertRaisesRegex(m.Refused, "already consumed"):
                    m.claim_once(root, "b"*64)
            raw = (root/"attempt-consumed.json").read_bytes()
            self.assertEqual(m.sha(raw), proof)
            self.assertIn(b'"approval_sha256":"' + b'a'*64 + b'"', raw)

    def test_real_scratch_acls_symlink_and_readback(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            file = root/"readable"
            raw = b"fixture exact sealed input"
            file.write_bytes(raw)
            file.chmod(0o440)
            options = dict(owner=os.getuid(), trust_root=root)
            self.assertEqual(m.read_pin(file, m.sha(raw), **options), raw)
            with self.assertRaisesRegex(m.Refused, "immutable"):
                m.read_pin(file, m.sha(raw), immutable=True, **options)
            link = root/"alias"; link.symlink_to(file)
            with self.assertRaisesRegex(m.Refused, "invalid"):
                m.read_pin(link, m.sha(raw), **options)

    @unittest.skipUnless(os.getenv("CORE_ARCHIVE_WIRE_FIXTURE"), "exact archive wire sample required")
    def test_exact_archive_wire_is_wired_before_reservation(self):
        path = Path(os.environ["CORE_ARCHIVE_WIRE_FIXTURE"])
        raw = path.read_bytes()
        self.assertEqual(m.sha(raw), m.ARCHIVE_WIRE_SHA)
        def read_named(file, pin, **kwargs):
            if file == m.ARCHIVE_CHECKER and pin == m.ARCHIVE_CHECKER_SHA:
                return b"not executed in this test"
            if file == m.ARCHIVE_WIRE and pin == m.ARCHIVE_WIRE_SHA and kwargs["immutable"]:
                return raw
            self.fail("unexpected wire source or pin")
        def unrelated(*args, **kwargs):
            return "original path"
        dispatch = SimpleNamespace(dispose_stopped_payload=unrelated, seal_retained_archive=unrelated,
                                   ORDINARY_IMAGE_WORKFLOWS={})
        with patch.object(m, "read_pin", side_effect=read_named):
            m.prepare_archive_wire(dispatch)
        self.assertIsNot(dispatch.dispose_stopped_payload, unrelated)
        self.assertIsNot(dispatch.seal_retained_archive, unrelated)
        unrelated_resource = {"repository": "unrelated", "details": {}}
        self.assertEqual(dispatch.seal_retained_archive(None, None, unrelated_resource), "original path")

    def test_only_reviewed_empty_package_can_pass_a_source_pin(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            a = root / "__init__.py"
            b = root / "another.py"
            a.touch(mode=0o440)
            b.touch(mode=0o440)
            options = dict(owner=os.getuid(), trust_root=root)
            with patch.object(m, "EMPTY_PACKAGE", a):
                self.assertEqual(m.read_pin(a, m.EMPTY_PACKAGE_SHA256, **options), b"")
                with self.assertRaisesRegex(m.Refused, "file pin differs"):
                    m.read_pin(b, m.EMPTY_PACKAGE_SHA256, **options)
                with self.assertRaisesRegex(m.Refused, "file pin differs"):
                    m.read_pin(a, "f"*64, **options)

    def test_versioned_plan_and_worker_never_use_previous_binary(self):
        self.assertEqual(m.REVIEW, m.EVIDENCE / "review-2")
        self.assertEqual(m.PLAN_PATH, m.REVIEW / "plan.json")
        self.assertEqual(m.SUPERVISOR, m.REVIEW / "strix_core_one_job.py")
        data = approved()
        old = m.EVIDENCE / "strix_core_one_job.py"
        claims = data["source_closure"]
        with self.assertRaisesRegex(m.Refused, "fixed source pins missing"):
            m.parse_plan(m.canon(data | {"source_closure": {p: h for p, h in claims.items()
                                                            if p != str(m.SUPERVISOR)}}))
        self.assertIn(str(old), claims)

    def test_privilege_dropped_exec_uses_review2_path_and_one_inherited_fd(self):
        expected = ["/usr/bin/python3", "-I", "-B", str(m.SUPERVISOR), "launch"]
        def run(argv, **kw):
            import socket
            self.assertEqual(argv[:5], expected)
            self.assertEqual(kw["pass_fds"], (int(argv[5]),))
            self.assertEqual((kw["user"], kw["group"], kw["extra_groups"]), (1000,1000,[975]))
            self.assertEqual(kw["cwd"], "/")
            self.assertNotIn("PYTHONPATH", kw["env"])
            with socket.socket(fileno=os.dup(kw["pass_fds"][0])) as peer:
                self.assertTrue(peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            return SimpleNamespace(returncode=0)
        with patch("pwd.getpwnam", return_value=SimpleNamespace(pw_dir="/home/standard",
                   pw_name="standard",pw_uid=1000,pw_gid=1000)), patch("grp.getgrnam",
                   return_value=SimpleNamespace(gr_gid=975)), patch("subprocess.run",side_effect=run):
            self.assertEqual(m._service("launch", approved()).returncode, 0)

    def test_startup_imports_are_pinned_before_a_candidate_is_claimed(self):
        from tools import strix_core_custody_launcher as launcher
        installed = launcher.V1_TOOLS / "runner_fleet"
        package = SimpleNamespace(__path__=[str(Path(launcher.worker.__file__).parent / "runner_fleet")])
        source = {n: SimpleNamespace(__file__=str(installed / (n+".py"))) for n in launcher.LEGACY_IMPORTS}
        events = []
        def load(name):
            events.append(("load",name))
            if name == "tools.runner_fleet":
                return package
            return source.get(name.rsplit(".",1)[-1], SimpleNamespace())
        def read(path, pin):
            events.append(("pin",path.stem))
            self.assertEqual(launcher.LEGACY_IMPORTS[path.stem],pin)
        with patch.dict(sys.modules), patch.object(launcher.importlib, "import_module", side_effect=load), \
             patch.object(sys, "path", list(sys.path)):
            sys.modules.pop("runner_fleet",None)
            for n in ("image_maintenance","ordinary_generation"):
                sys.modules.pop("tools.runner_fleet."+n,None)
            launcher.prepare_worker_startup_imports(read)
            self.assertIs(sys.modules["tools.runner_fleet.image_maintenance"],source["image_maintenance"])
            self.assertEqual(events[1:5],[("pin",n) for n in launcher.LEGACY_IMPORTS])
            sys.modules["tools.runner_fleet.image_maintenance"]=SimpleNamespace()
            with self.assertRaisesRegex(Exception,"conflicting legacy dependency alias"):
                launcher.prepare_worker_startup_imports(read)

    def test_teardown_report_uses_exact_job_and_fails_when_uncertain(self):
        opts = dict(claim_digest="a"*64, original_digest=m.V1_RECEIPT,
                    runner_removed=True, guest_stopped=True)
        row = dict(repository="runspindle-core", requested_job=m.SCOPE["job_id"], phase="destroyed",
                   details={"run_id": m.SCOPE["run_id"], "workflow_id": m.SCOPE["workflow_id"]})
        self.assertIn(b'"destroyed_rows":1', m.rollback_report([row], **opts))
        for bad in ([row | {"phase": "uncertain"}], [row, row], [row | {"details": {}}]):
            with self.subTest(bad=bad), self.assertRaises(m.Refused):
                m.rollback_report(bad, **opts)
        with self.assertRaises(m.Refused):
            m.rollback_report([row], **(opts | {"runner_removed": False}))
