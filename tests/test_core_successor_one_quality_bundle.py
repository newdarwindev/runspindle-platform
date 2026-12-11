from dataclasses import replace
from unittest import TestCase

from tools import core_successor_one_quality_bundle as b
from tests import test_core_successor_issuer as fake_issue
from tests import test_core_successor_launcher as fake_launch


class ExactQualityBundleTests(TestCase):
    def setUp(self):
        self.f=fake_launch.SeparateLaunchTests()
        self.f.setUp()
        self.l,self.approval,self.escrow,self.manifest=self.f.bindings()
        self.word=b.claim.raw
        files=self.f.files
        predecessor_policy={"source_participants":{"dispatcher":"5"*64,"state":"6"*64,"archive":"b"*64},
                            "policy_version":1}
        self.policy=self.word(predecessor_policy)
        old={k:f"synthetic {k}" for k in b.PRESERVED}
        old["writer_policy_sha256"]=b.sha(self.policy)
        self.original=self.word(old)
        self.e3=self.word({"epoch":3,"record_sha256":"e"*64,
                          "legacy_dispatcher_sha256":"5"*64,"legacy_receipt_sha256":b.sha(self.original)})
        self.writer=self.word(predecessor_policy|{"source_participants":
                         predecessor_policy["source_participants"]|{
                             "dispatcher":files[b.ROLE_PATHS["worker.py"]],"state":files[b.STATE]}})
        verifier=b.sha(self.word({"custody_transition_gate.py":files[b.ROLE_PATHS["custody.py"]],
                                   "custody_transition.py":files[b.WITNESS]}))
        candidate={"dispatcher_sha256":files[b.ROLE_PATHS["worker.py"]],"verifier_sha256":verifier,
                   "writer_policy_sha256":b.sha(self.writer)}
        self.record=self.word({"version":2,"scope":"strix-ordinary-serial","epoch":4,
                               "preserved":{k:old[k] for k in b.PRESERVED},"candidate":candidate,
                               "predecessor":{"receipt_sha256":b.sha(self.original),
                                              "dispatcher_sha256":"5"*64,"writer_policy_sha256":b.sha(self.policy)}})
        self.sel={"epoch":4,"record_sha256":b.sha(self.record),"legacy_dispatcher_sha256":"5"*64,
                  "legacy_receipt_sha256":b.sha(self.original),"predecessor_selector_sha256":b.sha(self.e3),
                  "launch_approval_sha256":self.l.approval_sha256,"job_cohort":{
                      k:self.f.scope[k] for k in ("repository","head_sha","run_id","attempt")}}|candidate
        self.sel["job_cohort"].update(workflow_id=402,job_ids=[800])
        self.stop={"generation":4,"kind":"exact-E4-stop-and-preserve-no-retry",
                   "previous_marker_sha256":self.l.spent_before_sha256,
                   "on_failure":"preserve-claim-selector-and-evidence;locally-reconcile-only",
                   "jobs":[800],"write_prior_epoch":False,"may_retry":False,"implicit_fallback":False}
        self.inspector={"ready_for_review":True,"execution_authority":False,
                        "current_attempt_first_quality_unassigned":True,"current_job":"validation / quality",
                        "protected_queue_or_claim_mutation":False}
        self.req=b.sha(self.word({"action":"exact-first-quality-only","approval":self.l.approval_sha256,
                                  "escrow":self.l.escrow_sha256,"scope":b.json_record(self.approval)}))

    def packet(self, *, selector=None, inspector=None, rollback=None):
        row=self.word(self.sel if selector is None else selector)
        stop=self.word(self.stop if rollback is None else rollback)
        inspect=self.word(self.inspector if inspector is None else inspector)
        a={"kind":"external-core-successor-versioned-binding","generation":4,
           "old_provenance_selector_sha256":b.sha(self.e3),"new_selector_sha256":b.sha(row),
           "launch_approval_sha256":self.l.approval_sha256,"request_sha256":self.req,
           "worker_sha256":self.f.files[b.ROLE_PATHS["worker.py"]],
           "state_sha256":self.f.files[b.STATE],"first_quality_job_id":800,"ledger":"/fixture/ledger"}
        active=self.word(a)
        p=b.provider.DetachedProviderPins(b.sha(active),"core-successor-epoch4",b.sha(self.e3),b.sha(row),
           self.l.approval_sha256,self.req,a["worker_sha256"],a["state_sha256"],800)
        pins=b.OutsideLaunch(self.l,p,b.sha(self.record),b.sha(self.writer),b.sha(self.e3),b.sha(self.original),
                             b.sha(stop),b.sha(inspect),402)
        return pins,(self.approval,self.escrow,self.manifest,active,row,self.record,self.writer,self.e3,
                     self.original,self.policy,stop,inspect)

    def test_existing_read_only_issuer_produces_digest_only(self):
        f=fake_issue.IssueEscrowTests()
        f.setUp()
        pins,policy,approval,preflight=f.packet()
        status=b.inspect_issue_inputs(pins,policy,approval,preflight,f.source)
        self.assertFalse(status["issue_executed"])
        self.assertFalse(status["execution_authority"])
        self.assertTrue(b.claim.pin(status["would_be_escrow_sha256"]))

    def test_native_preflight_retains_exact_source_digest_without_permission(self):
        state=b.evidence_only(self.manifest,"8"*64,self.inspector,exact_marker_pin="8"*64,
              actual_worker_manifest_pin=b.sha(self.manifest),detached_source_manifest_pin="9"*64)
        self.assertFalse(state["may_issue"]);self.assertFalse(state["may_launch"])
        self.assertEqual(state["staged_issuer_sha256"],self.f.files[b.ROLE_PATHS["issuer.py"]])
        for drift in (self.inspector|{"execution_authority":True},self.inspector|{"current_job":"validation / auth_2"}):
            with self.assertRaises(ValueError):
                b.evidence_only(self.manifest,"8"*64,drift,exact_marker_pin="8"*64,
                 actual_worker_manifest_pin=b.sha(self.manifest),detached_source_manifest_pin="9"*64)

    def test_first_quality_rebind_exact_component_and_existing_scope(self):
        p,args=self.packet()
        self.assertEqual(b.validate_installed(p,*args)["job_id"],800)
        with self.assertRaises(ValueError): b.validate_installed(replace(p,workflow_id=403),*args)
        for i in (0,1,3,4,5,6,7,8,9,10,11):
            changed=list(args);changed[i]=changed[i]+b"x"
            with self.subTest(index=i),self.assertRaises(ValueError):
                b.validate_installed(p,*changed)

    def test_validly_rehashed_historical_and_widened_or_retry_inputs_rejected(self):
        selected=self.sel["job_cohort"]
        for patch in ({"epoch":3},{"job_cohort":selected|{"job_ids":[800,801]}},
                      {"job_cohort":selected|{"workflow_id":999}},
                      {"job_cohort":selected|{"job_ids":[801]}},
                      {"launch_approval_sha256":"9"*64}):
            p,args=self.packet(selector=self.sel|patch)
            with self.assertRaises(ValueError): b.validate_installed(p,*args)
        for change in ({"may_retry":True},{"implicit_fallback":True},{"write_prior_epoch":True}):
            p,args=self.packet(rollback=self.stop|change)
            with self.assertRaises(ValueError): b.validate_installed(p,*args)
        p,args=self.packet(inspector=self.inspector|{"execution_authority":True})
        with self.assertRaises(ValueError): b.validate_installed(p,*args)

    def test_actual_fixture_fds_cannot_mean_protected_namespace_or_run(self):
        import os
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        p,_=self.packet()
        with TemporaryDirectory() as d:
            fd=os.open(d,os.O_RDONLY|os.O_DIRECTORY)
            try:
                reader=b.NativeBundleReadback(p,fd,"4"*64,None,None)
                with self.assertRaises(ValueError): reader()
                with patch.object(b.launcher,"run_reviewed_first_quality") as runner:
                    with self.assertRaises(ValueError):
                        b.invoke_once(fd,fd,p,reader,None,clock=lambda:0)
                    runner.assert_not_called()
            finally:
                os.close(fd)

    def test_source_has_no_shell_cli_or_artifact_publish_entry(self):
        from pathlib import Path
        source=Path(b.__file__).read_text()
        self.assertNotIn("__main__",source)
        self.assertNotIn("O_WRONLY",source)
        self.assertNotIn("issuer.issue_reviewed_release(",source)
        with self.assertRaises(ValueError): b.invoke_once(-1,-1,None,None,None,clock=lambda:0)
