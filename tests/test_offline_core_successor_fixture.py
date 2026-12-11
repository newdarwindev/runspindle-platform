"""Run actual Linux subprocesses, FLOCK, socket credentials and private file fsyncs."""
import json
from pathlib import Path
import subprocess
import sys
from unittest import TestCase

from tools import offline_core_successor_fixture as fixture


class OfflineSuccessorEntryTests(TestCase):
    def test_launcher_entrypoint_qualifies_three_exact_serial_fixture_jobs(self):
        path = Path(fixture.__file__).resolve()
        result = subprocess.run([sys.executable, "-I", "-B", str(path), "--self-test"],
                                capture_output=True, check=True, text=True, timeout=15)
        self.assertEqual(json.loads(result.stdout), {
            "fixture_only": True, "status": "passed", "completed": [801, 802, 803],
            "claimed": [801, 802, 803], "previous_marker_preserved": False,
        })

    def test_single_quality_entry_has_exact_claim_and_custody(self):
        res = fixture.run_fixture(count=1)
        self.assertEqual((res["status"], res["claimed"], res["completed"]), ("passed", [801], [801]))

    def test_reject_missing_approval_before_any_claim_or_worker_completion(self):
        result = fixture.run_fixture(approved=False)
        self.assertEqual((result["status"], result["claimed"], result["completed"]), ("stopped", [], []))

    def test_real_kernel_proof_rejects_either_missing_lock_and_both_scope_drifts(self):
        for fault in ("manager-not-held", "custody-not-held", "wrong-job", "wrong-generation",
                      "exit-before-ack"):
            with self.subTest(fault=fault):
                result = fixture.run_fixture(fault)
                self.assertEqual((result["status"], result["claimed"], result["completed"]),
                                 ("stopped", [], []))

    def test_no_replace_preserves_prior_claim_and_prevents_implicit_fallback(self):
        result = fixture.run_fixture(replay=True)
        self.assertEqual((result["status"], result["claimed"], result["completed"]),
                         ("stopped", [801], []))
        self.assertTrue(result["previous_marker_preserved"])

    def test_ack_without_terminal_proof_preserves_claim_and_does_not_continue(self):
        for fault in ("exit-after-ack", "failed", "assignment-drift", "teardown-missing",
                      "receipt-replayed"):
            with self.subTest(fault=fault):
                result = fixture.run_fixture(fault, fault_index=1)
                self.assertEqual((result["status"], result["claimed"], result["completed"]),
                                 ("stopped", [801, 802], [801]))
