from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from unittest import TestCase

from tools import core_successor_issue_operator as op
from tools import core_successor_issuer as issuer


class BoundedIssueOperator(TestCase):
    def setUp(self):
        self.context={"version":1,**dict.fromkeys(
              "worker_manifest controller_manifest launch_manifest startup_config startup_source interpreter "
              "previous_launcher previous_issuer old_marker launch_bundle_source".split(),"a"*64)}
        self.context["previous_issuer"]="9"*64
        self.raw=op.canonical(self.context); self.ctx=op.hash_bytes(self.raw)
        self.files={v:f"{i:064x}" for i,v in enumerate(op.ROLE_MAP.values(),1)}
        self.scope={"repository":"fixture/fleet","run_id":177,"attempt":1,"head_sha":"a"*40,
                    "workflow_blob":"b"*40,"image_sha256":"c"*64}
        self.native={"ready_for_review":True,"current_attempt_first_quality_unassigned":True,
          "current_job":"validation / quality","execution_authority":False,
          "protected_queue_or_claim_mutation":False,"read_at_unix":980}
        self.remaining=list(range(800,808))

    def preview(self,**changes):
        return op.preview_contract(self.ctx,self.context,self.files,self.scope,800,
              changes.get("remaining",self.remaining),799,changes.get("native",self.native),
              changes.get("github_at",992),changes.get("now",1000))

    def test_preview_stable_for_exact_captured_inputs_without_authority_bytes(self):
        p=self.preview()
        self.assertEqual(op.canonical(p),op.canonical(self.preview()))
        self.assertFalse(p["approved"]);self.assertFalse(p["issue_executed"])
        self.assertFalse(p["execution_authority"]);self.assertFalse(p["protected_writes"])
        self.assertEqual(p["expires_at_unix"],1022)
        self.assertNotIn("approval",p)
        self.assertEqual(p["policy"],op.policy_contract(self.ctx,self.context,self.files,self.scope,800))

    def test_preview_refuses_stale_future_ambiguous_or_wider_queue(self):
        for kw in ({"github_at":969},{"github_at":1001},{"now":1041},
                   {"remaining":[799,*self.remaining[1:]]},{"remaining":[800]*8},
                   {"native":self.native|{"current_job":"validation / auth_2"}},
                   {"native":self.native|{"execution_authority":True}}):
            with self.assertRaises(op.Refused): self.preview(**kw)

    def test_synthetic_exact_approval_hash_matches_existing_issuer_preflight_without_issue(self):
        p=self.preview()
        a=op.canonical({"kind":"external-core-successor-issue-only","generation":4,"job_id":800,
           "policy_sha256":p["policy_sha256"],"preflight_sha256":p["preflight_sha256"],
           "launcher_sha256":p["policy"]["source_sha256"]["launcher.py"],
           "issuer_sha256":p["policy"]["issuer_sha256"]})
        self.assertEqual(sha256(a).hexdigest(),p["expected_approval_sha256_not_approval"])
        policy=op.canonical(p["policy"]); preflight=op.canonical(p["preflight"])
        plan={"kind":"external-exact-issue-only-invocation","generation":4,"context_sha256":self.ctx,
             "job_id":800,"device":11,"inode":22,"lock_inode":33,"policy_sha256":op.hash_bytes(policy),
             "preflight_sha256":op.hash_bytes(preflight),"approval_sha256":op.hash_bytes(a)}
        advanced=self.preview(now=1005,github_at=996,native=self.native|{"read_at_unix":986})
        self.assertEqual(op.reviewed_issuance_inputs(plan,self.ctx,advanced,policy,preflight,a,1009),p["preflight"])
        for change in ({"job_id":801},{"kind":"preview-only"},{"approval_sha256":"4"*64}):
            with self.assertRaises(op.Refused):
                op.reviewed_issuance_inputs(plan|change,self.ctx,advanced,policy,preflight,a,1009)
        with self.assertRaises(op.Refused):
            op.reviewed_issuance_inputs(plan,self.ctx,advanced,policy,preflight,a,1023)
        with self.assertRaises(op.Refused):
            op.reviewed_issuance_inputs(plan,self.ctx,advanced,policy,preflight,preflight,1009)

    def test_context_rejects_attempt_to_insert_approval_or_secret(self):
        self.assertEqual(op.input_context(self.raw,self.ctx),self.context)
        for patch in ({"version":True},{"approval":"x"},{"worker_manifest":"short"}):
            raw=op.canonical(self.context|patch)
            with self.assertRaises(op.Refused):op.input_context(raw,op.hash_bytes(raw))

    def test_uninstalled_isolated_entry_cannot_preview_issue_or_launch(self):
        source=Path(op.__file__).resolve()
        for name in ("preview","issue","launch"):
            result=subprocess.run([sys.executable,"-I","-S","-B",str(source),name,"1"*64,"2"*64],
                                  capture_output=True,timeout=5)
            self.assertEqual(result.returncode,2)
            self.assertEqual(result.stdout,b"")
