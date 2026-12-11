from copy import deepcopy
import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests import test_core_successor_one_quality_bundle as launch_fixture
from tools import core_successor_selector_publisher as s


class SelectorPublisherTests(TestCase):
    def setUp(self):
        f=launch_fixture.ExactQualityBundleTests()
        f.setUp()
        pins,args=f.packet()
        self.f=f
        self.pins=pins
        self.args=args
        self.scope=f.f.scope
        self.files=f.f.files
        self.sources={"dispatcher":self.files["tools/strix_pilot.py"],
                     "state":self.files["tools/core_custody_epoch4/state.py"],
                     "gate":self.files["tools/core_custody_epoch4/custody_transition_gate.py"],
                     "witness":self.files["tools/core_custody_epoch4/custody_transition.py"]}
        old=s.parse(f.original)
        old["image_sha256"]=self.scope["image_sha256"]
        self.old_receipt=s.canonical(old)
        self.old=s.canonical(s.parse(f.e3)|{"legacy_receipt_sha256":s.sha(self.old_receipt)})
        self.bundle={"escrow":f.escrow,"scope":self.scope,"job_id":800,"name":"validation / quality",
                     "workflow_id":402,"e3_spent_sha256":f.l.spent_before_sha256,
                     "worker_manifest":f.l.closure_sha256,"interpreter":f.l.interpreter_sha256}
        self.native=s.draft(self.bundle,self.sources,f.policy,self.old_receipt,self.old,"/fixture/ledger")

    def test_deterministic_native_selector_artifacts_and_actual_existing_launcher_binding(self):
        self.assertEqual(self.native,s.draft(self.bundle,self.sources,self.f.policy,self.old_receipt,self.old,"/fixture/ledger"))
        self.assertEqual(self.native["expected_approval_sha256_not_authority"],s.sha(self.f.approval))
        artifacts=self.native["artifacts"]
        sel=s.parse(artifacts["selection.json"])
        self.assertEqual(sel["job_cohort"]["job_ids"],[800])
        record_name="sha256-"+sel["record_sha256"]+".json"
        ref=s.parse(artifacts[record_name])
        self.assertEqual(ref["preserved"]["image_sha256"],self.scope["image_sha256"])
        self.assertEqual(sel["predecessor_selector_sha256"],s.sha(self.old))
        active=s.parse(artifacts["worker-activation.json"])
        self.assertEqual(active["launch_approval_sha256"],s.sha(self.f.approval))
        self.assertEqual(active["new_selector_sha256"],s.sha(artifacts["selection.json"]))
        self.assertEqual(active["ledger"],"/fixture/ledger")

    def test_historical_image_authority_and_sealed_approval_are_not_substitutable(self):
        for bundle in (self.bundle|{"name":"validation / auth_2"},
             self.bundle|{"scope":self.scope|{"image_sha256":"e"*64}},
             self.bundle|{"escrow":s.canonical(s.parse(self.f.escrow)|{"execution_authority":True})}):
            with self.assertRaises(ValueError):
                s.draft(bundle,self.sources,self.f.policy,self.old_receipt,self.old,"/fixture/ledger")
        p={"kind":"external-exact-E4-inactive-selector-and-activation-publication","generation":4,
           "context_sha256":"2"*64,"evidence_sha256":"3"*64,
           "approval_sha256":s.sha(self.f.approval),
           "artifact_sha256":{k:s.sha(v) for k,v in self.native["artifacts"].items()}}
        raw=s.canonical(p)
        self.assertEqual(s.prove_decision(raw,s.sha(raw),"2"*64,"3"*64,self.native,self.f.approval),p)
        with self.assertRaises(ValueError):
            s.prove_decision(raw,s.sha(raw),"2"*64,"3"*64,self.native,self.f.escrow)
        with self.assertRaises(ValueError):
            s.prove_decision(raw,"4"*64,"2"*64,"3"*64,self.native,self.f.approval)

    def test_real_nonblocking_exact_manager_fd_for_scratch_only(self):
        with TemporaryDirectory() as d:
            p=Path(d)/"manager.lock";p.touch()
            info=p.stat()
            stable=[info.st_dev,info.st_ino,info.st_uid,info.st_gid,info.st_mode&0o777]
            with p.open("rb") as foreign:
                fcntl.flock(foreign,fcntl.LOCK_EX|fcntl.LOCK_NB)
                with self.assertRaises(BlockingIOError):
                    with s.manager_lock(p,stable):self.fail("contended manager lock was obtained")
            with s.manager_lock(p,stable):pass
            with self.assertRaises(s.Refused):
                with s.manager_lock(p,[info.st_dev,0,info.st_uid,info.st_gid,info.st_mode&0o777]):pass

    def test_existing_claim_is_never_reinterpreted_as_permission(self):
        import os
        from tools import core_successor_issuer as escrow
        with TemporaryDirectory() as d:
            root=Path(d)
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            attrs={"uid":os.getuid(),"device":root.stat().st_dev}
            try:
                s.check_no_claim(escrow,fd,attrs)
                c=root/"claims"; c.mkdir(mode=0o700)
                s.check_no_claim(escrow,fd,attrs)
                sentinel=c/"already-spent.json"; sentinel.write_bytes(b"original fixture")
                with self.assertRaises(s.Refused):s.check_no_claim(escrow,fd,attrs)
                self.assertEqual(sentinel.read_bytes(),b"original fixture")
            finally:os.close(fd)

    def test_only_protected_shape_no_launch_cli(self):
        import ast
        source=Path(s.__file__).read_bytes()
        tree=ast.parse(source)
        n={x.name:ast.unparse(x) for x in tree.body if isinstance(x,ast.FunctionDef)}
        self.assertIn("publish-inactive",n["main"])
        self.assertNotIn("run_reviewed_first_quality(",source.decode())
        self.assertNotIn("issue_reviewed_release(",source.decode())
        for a in (["x","launch"],["x","publish-inactive"],["x","preview"]):
            with self.assertRaises(ValueError):s.protected_cli(a)
