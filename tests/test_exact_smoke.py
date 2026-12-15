from dataclasses import replace
import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock, patch
from tools.runner_fleet.exact_smoke import Smoke
from tools.runner_fleet.github_jobs import Attempt, RoutingError

class ExactSmokeTests(unittest.TestCase):
    def setUp(self):
        self.pin = Smoke(329000935, "newdarwindev/runspindle-platform", 1456482803,
                         "refs/heads/ci/checkout-smoke-fixture", "a"*40, 417676339,
                         "b"*40, 123, 1, 456, "runspindle-strix-direct-123-1-quality")
        self.attempt = Attempt(self.pin.route, 123, 1, "a"*40, "b"*40)
        self.job = dict(id=456, head_sha="a"*40, run_id=123, run_attempt=1,
                        name="validation / quality", labels=[self.pin.label],
                        status="queued", runner_id=None, runner_name=None)

    def test_exact_unassigned_job(self):
        self.assertEqual(self.pin.verify(self.attempt, [self.job]), self.job)

    def test_report_is_atomic_checksummed_and_never_overwritten(self):
        from tools.runner_fleet.exact_smoke import persist_report
        from tools.runner_fleet.github_jobs import RoutingError
        with tempfile.TemporaryDirectory(prefix="exact-smoke-report-test-",
                                         dir="/srv/builds/runspindle-quality") as directory:
            report = {"exact_smoke": vars(self.pin), "cleanup": "verified",
                      "exact_smoke_readback": self.pin.sha + "\\n" + self.pin.workflow_blob}
            path, digest = persist_report(report, directory)
            payload = path.read_bytes()
            self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
            envelope = json.loads(payload)
            canonical = json.dumps(report, sort_keys=True, separators=(",", ":"),
                                   ensure_ascii=False).encode()
            self.assertEqual(envelope["report_sha256"], hashlib.sha256(canonical).hexdigest())
            self.assertEqual(envelope["report"], report)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                persist_report(report, directory)
            self.assertEqual(path.read_bytes(), payload)
        with tempfile.TemporaryDirectory(prefix="exact-smoke-report-test-") as directory:
            with self.assertRaisesRegex(RoutingError, "build volume"):
                persist_report({"exact_smoke": vars(self.pin)}, directory)

    def test_pilot_records_failed_readback_before_rejection_and_persists_it(self):
        from tools import strix_pilot
        from tools.runner_fleet.exact_smoke import persist_report
        self.assertIs(strix_pilot.persist_report, persist_report)
        for code, output in ((1, "partial diagnostic\n"), (0, "x" * 4096),
                             (0, "y" * 4097), (1, None)):
            with self.subTest(code=code, length=len(output or "")):
                machine = Mock()
                machine.ssh.return_value = CompletedProcess([], code, output, "private stderr")
                resource = {"id": "fixture"}
                report = {"exact_smoke": vars(self.pin), "job": {"conclusion": "success"}}
                with self.assertRaisesRegex(RoutingError, "readback failed"):
                    strix_pilot.collect_smoke_readback(machine, resource, self.pin, (), report)
                machine.ssh.assert_called_once_with(
                    resource, self.pin.readback_script(()), timeout=30, check=False,
                    retain_nonsecret_output=True,
                )
                self.assertEqual(report["exact_smoke_readback"], {
                    "returncode": code, "stdout": (output or "")[:4096],
                    "stdout_truncated": len(output or "") > 4096,
                })
                with tempfile.TemporaryDirectory(dir="/srv/builds/runspindle-quality") as directory:
                    target, digest = strix_pilot.persist_report(report, directory)
                    payload = target.read_bytes()
                    self.assertEqual(hashlib.sha256(payload).hexdigest(), digest)
                    self.assertEqual(json.loads(payload)["report"], report)
                    self.assertNotIn(b"private stderr", payload)

    def test_pilot_retains_only_reviewed_smoke_diagnostics_and_verifies_readback(self):
        from tools import strix_pilot
        machine = Mock()
        resource = {"id": "fixture"}
        machine.ssh.return_value = CompletedProcess([], 0, '["Worker_old.log"]')
        baseline = strix_pilot.collect_smoke_worker_baseline(machine, resource, self.pin)
        self.assertEqual(baseline, ("Worker_old.log",))
        machine.ssh.assert_called_once_with(
            resource, self.pin.worker_baseline_script(), timeout=30, check=False,
            retain_nonsecret_output=True,
        )
        proof = (self.pin.sha + "\n" + self.pin.workflow_blob +
                 "\nv24.1.0\ncheckout_node24_process_start=verified\n")
        machine.ssh.return_value = CompletedProcess([], 0, proof, "private stderr")
        report = {}
        strix_pilot.collect_smoke_readback(machine, resource, self.pin, baseline, report)
        machine.ssh.assert_called_with(
            resource, self.pin.readback_script(baseline), timeout=30, check=False,
            retain_nonsecret_output=True,
        )
        self.assertEqual(report, {"exact_smoke_readback": {
            "returncode": 0, "stdout": proof, "stdout_truncated": False,
        }})
        machine.ssh.return_value = CompletedProcess([], 1, '[]')
        with self.assertRaises(RoutingError):
            strix_pilot.collect_smoke_worker_baseline(machine, resource, self.pin)

    def test_smoke_keeps_24_gib_overlay_and_exact_cleanup_image(self):
        from tools import strix_pilot
        from tools.runner_fleet.exact_smoke import IMAGE_SHA
        self.assertEqual(strix_pilot.guest_disk_plan(self.pin.route),
                         (48, 24 * strix_pilot.GIB))
        self.assertEqual(strix_pilot.guest_disk_plan(self.pin.route, exact_smoke=True),
                         (24, 0))
        self.assertNotIn(IMAGE_SHA, strix_pilot.stopped_image_shas(
            self.pin.repository, self.pin.workflow_id))
        self.assertIn(IMAGE_SHA, strix_pilot.stopped_image_shas(
            self.pin.repository, self.pin.workflow_id, exact_smoke=True))

    def test_uncertain_cleanup_keeps_smoke_image_and_job_separate(self):
        from tools import strix_pilot
        from tools.runner_fleet.exact_smoke import IMAGE_SHA
        state = Mock()
        resource = {
            "id": "abc", "slot": 0, "repository": "runspindle-platform",
            "phase": "cleaning", "runner_name": "runspindle-fleet-abc",
            "requested_job": self.pin.job_id,
            "details": {"isolated_direct_pilot": True,
                        "workflow_id": self.pin.workflow_id,
                        "image_sha256": IMAGE_SHA, "run_id": self.pin.run_id,
                        "guest_payload_disposal": {}, "exact_smoke": vars(self.pin)},
        }
        guest = {"resource_id": "abc", "ActiveState": "inactive", "MainPID": 0}

        def check(row=resource, job=self.job):
            state.db.execute.return_value.fetchall.return_value = [(
                json.dumps({"job": job}),
            )]
            with patch.object(Path, "exists", return_value=False):
                return strix_pilot.verified_stopped_resource(
                    state, Mock(), Mock(return_value=guest), row)

        self.assertEqual(check()[0], self.pin.repository)
        for altered in (None, {**vars(self.pin), "run_id": 999}):
            with self.subTest(altered=altered), self.assertRaises(RuntimeError):
                check(resource | {"details": resource["details"] | {"exact_smoke": altered}})
        with self.assertRaises(RuntimeError):
            check(resource | {"details": resource["details"] | {
                "image_sha256": strix_pilot.VALIDATION_IMAGE_SHA}})
        for field, value in (("labels", ["runspindle-strix-direct-123-1-other"]),
                             ("head_sha", "c" * 40), ("run_attempt", 2),
                             ("name", "validation / component")):
            with self.subTest(field=field), self.assertRaises(RuntimeError):
                check(job=self.job | {field: value})

    def test_recovery_helpers_keep_backend_test_seam_and_module_fallbacks(self):
        from tools import strix_pilot
        source = Path(strix_pilot.__file__).read_text()
        self.assertIn('getattr(backend, "ROOT", fleet_backend.ROOT)', source)
        self.assertIn('getattr(backend, "digest", fleet_backend.digest)', source)
        self.assertIn('getattr(backend, "sync_directory", sync_directory)', source)

    def test_checkout_smoke_ref_is_not_an_ordinary_platform_job(self):
        from tools import strix_pilot
        boundary = strix_pilot.require_checkout_smoke_lane
        for branch in ("ci/checkout-smoke-fixture", "ci/checkout-smoke-other"):
            with self.subTest(branch=branch), self.assertRaisesRegex(
                RoutingError, "requires exact admission",
            ):
                boundary(self.pin.route, branch, None)
        self.assertIsNone(boundary(self.pin.route, "main", None))
        self.assertIsNone(boundary(self.pin.route, "ci/other-validation", None))
        self.assertIsNone(boundary(self.pin.route, "ci/checkout-smoke-fixture", self.pin))
        with self.assertRaisesRegex(RoutingError, "exact smoke ref changed"):
            boundary(self.pin.route, "ci/checkout-smoke-other", self.pin)
        with self.assertRaises(RoutingError):
            boundary(self.pin.route, None, None)

    def test_contract_rejects_authority_expansion(self):
        for field, value in dict(owner_id=1, repository="Kozinas/fixture",
                repository_id=1, ref="refs/heads/main", sha="main", workflow_id=1,
                workflow_blob="main", run_id=True, attempt=0, job_id=-1,
                label="self-hosted").items():
            with self.subTest(field=field), self.assertRaises(RoutingError):
                replace(self.pin, **{field:value})

    def test_attempt_drift(self):
        for field,value in dict(run_id=124, attempt=2, sha="c"*40,
                                workflow_blob="c"*40).items():
            with self.subTest(field=field), self.assertRaises(RoutingError):
                self.pin.verify(replace(self.attempt, **{field:value}), [self.job])

    def test_job_drift_assignment_generic_label_and_extra_job(self):
        for field,value in dict(id=457, head_sha="c"*40, run_id=124, run_attempt=2,
                name="validation / component", labels=["self-hosted"],
                status="in_progress", runner_id=1, runner_name="other").items():
            with self.subTest(field=field), self.assertRaises(RoutingError):
                self.pin.verify(self.attempt, [self.job | {field:value}])
        for jobs in ([], [self.job, self.job]):
            with self.assertRaises(RoutingError):
                self.pin.verify(self.attempt, jobs)

    def test_no_default_image_or_validation_image_substitution(self):
        from tools.runner_fleet.exact_smoke import IMAGE_PATH, IMAGE_SHA, MANIFEST_SHA256
        self.pin.verify_manifest(dict(candidate_path=IMAGE_PATH, sha256=IMAGE_SHA), MANIFEST_SHA256)
        for value in ({}, dict(candidate_path=IMAGE_PATH, sha256="c"*64),
                      dict(candidate_path="/var/lib/runspindle-fleet/images/candidate-45811b5b28f5.qcow2", sha256=IMAGE_SHA)):
            with self.assertRaises(RoutingError):
                self.pin.verify_manifest(value, MANIFEST_SHA256)
        with self.assertRaises(RoutingError):
            self.pin.verify_manifest(dict(candidate_path=IMAGE_PATH, sha256=IMAGE_SHA), "c"*64)

    def test_expanded_profiles_rejected_before_support_or_guest_access(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from tools import strix_pilot
        with patch.object(strix_pilot.socket, 'gethostname', return_value='kali-strix1'), \
             patch.object(strix_pilot, 'third_ordinary_slot_enabled', return_value=True), \
             patch.object(strix_pilot, 'light_slot_enabled', return_value=False), \
             patch.object(strix_pilot, 'mixed_slots_enabled', return_value=False):
            with self.assertRaisesRegex(RoutingError, 'single guest'):
                strix_pilot.run(SimpleNamespace(smoke=self.pin))

    def test_runtime_proof_requires_pinned_checkout_process_start(self):
        from tools.runner_fleet.exact_smoke import node24_checkout_invocation
        prefix = '[2026-12-07 12:00:00Z INFO ProcessInvokerWrapper] '
        lines = ['Starting process:',
                 "  File name: '/home/runner/runner/externals/node24/bin/node'",
                 '  Arguments: \'"/home/runner/runner/_work/_actions/actions/checkout/93cb6efe18208431cddfb8368fd83d5badbf9bfd/dist/index.js"\'',
                 'Process started with process id 123, waiting for process exit.']
        proof = '\n'.join(prefix + line for line in lines)
        self.assertTrue(node24_checkout_invocation(proof))
        for bad in [proof.replace('node24', 'node20'),
                    proof.replace('ProcessInvokerWrapper', 'ProcessInvoker'),
                    proof.replace('INFO ProcessInvokerWrapper] ', 'INFO ScriptHandler] echo '),
                    proof.replace('93cb6efe', 'deadbeef'),
                    proof.replace('INFO ProcessInvoker', 'INFO ScriptHandler'),
                    '\n'.join(prefix + line for line in lines[:-1]),
                    proof.replace("Starting process:", 'echo Starting process:'),
                    proof.replace('dist/index.js', 'dist/other.js')]:
            self.assertFalse(node24_checkout_invocation(bad))

    def test_generated_remote_parser_compiles(self):
        script = self.pin.readback_script(())
        python = script.split("python3 - <<'NODEPROOF'\n", 1)[1].split('\nNODEPROOF', 1)[0]
        compile(python, '<smoke guest readback>', 'exec')

    def test_worker_process_proof_must_come_from_new_log(self):
        from tools.runner_fleet.exact_smoke import fresh_checkout_invocation
        prefix = '[2026-12-07 12:00:00Z INFO ProcessInvokerWrapper] '
        proof = '\n'.join(prefix + line for line in (
            'Starting process:',
            "  File name: '/home/runner/runner/externals/node24/bin/node'",
            '  Arguments: \'"/home/runner/runner/_work/_actions/actions/checkout/93cb6efe18208431cddfb8368fd83d5badbf9bfd/dist/index.js"\'',
            'Process started with process id 123, waiting for process exit.',
        ))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'Worker_old.log').write_text(proof)
            self.assertFalse(fresh_checkout_invocation(root, ('Worker_old.log',)))
            (root / 'Worker_new.log').write_text('unrelated worker output')
            self.assertFalse(fresh_checkout_invocation(root, ('Worker_old.log',)))
            (root / 'Worker_new.log').write_text(proof)
            self.assertTrue(fresh_checkout_invocation(root, ('Worker_old.log',)))

    def test_worker_baseline_is_bounded_and_parsed(self):
        self.assertEqual(self.pin.parse_worker_baseline(CompletedProcess([], 0, '["Worker_old.log"]\n')),
                         ('Worker_old.log',))
        for value in ('["../Worker_old.log"]', '["Worker_a.log","Worker_a.log"]',
                      '["Worker_z.log","Worker_a.log"]', 'not json'):
            with self.subTest(value=value), self.assertRaises(RoutingError):
                self.pin.parse_worker_baseline(CompletedProcess([], 0, value))
        with self.assertRaises(RoutingError):
            self.pin.parse_worker_baseline(CompletedProcess([], 1, '[]'))

    def test_independent_readback_must_match_all_four_records(self):
        from subprocess import CompletedProcess
        good = '\n'.join((self.pin.sha, self.pin.workflow_blob, 'v24.11.1',
                          'checkout_node24_process_start=verified')) + '\n'
        self.pin.verify_readback(CompletedProcess([], 0, good))
        for result in (CompletedProcess([], 1, good),
                       CompletedProcess([], 0, good.replace(self.pin.sha, 'c'*40)),
                       CompletedProcess([], 0, good.replace(self.pin.workflow_blob, 'c'*40)),
                       CompletedProcess([], 0, good.replace('v24.', 'v20.')),
                       CompletedProcess([], 0, good.replace('=verified', '=missing')),
                       CompletedProcess([], 0, good + 'extra\n')):
            with self.subTest(result=result), self.assertRaises(RoutingError):
                self.pin.verify_readback(result)
