"""Exact-owner scope and durable one-attempt controls, with local fixtures."""
import os
from pathlib import Path
import tempfile
import unittest

from tools import strix_core_one_job as m


def approved():
    closure = [*("core-auth2-one-job/worker/tools/" + n for n in
                 ("strix_pilot.py", "strix_core_custody_launcher.py")),
               *("tools/runner_fleet/" + n for n in ("custody_coexistence.py", "custody_transition_issuer.py")),
               *("custody-v2/" + n for n in ("custody_transition.py", "custody_transition_gate.py", "state.py")),
                "core-auth2-one-job/strix_core_one_job.py"]
    return dict(version=1, scope=dict(m.SCOPE), repository_id=90,
                issuer_request_sha256="f"*64, activation_sha256="a"*64, selector_sha256="b"*64,
                image_sha256="c"*64, source_closure={str(m.OPT / n): "d"*64 for n in closure})


class BoundOneJobTests(unittest.TestCase):
    def test_scope_drift(self):
        data = approved()
        self.assertEqual(m.parse_plan(m.canon(data)), data)
        for k in m.SCOPE:
            with self.subTest(field=k), self.assertRaisesRegex(m.Refused, "scope changed"):
                m.parse_plan(m.canon(data | {"scope": dict(m.SCOPE) | {k: None}}))
        with self.assertRaisesRegex(m.Refused, "closure"):
            m.parse_plan(m.canon(data | {"source_closure": {}}))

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
