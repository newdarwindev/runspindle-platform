from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests import test_core_post_canary_review as witness
from tools import core_successor_root_observers as c


class CoordinatorTests(TestCase):
    def setUp(self):
        setup=witness.ReviewTests()
        setup.setUp()
        self.f=setup
        cohort=((503,"validation / mutation_4"),(504,"validation / quality"),
                *((i,"validation / fixture-"+str(i)) for i in range(505,512)))
        setup.scope=replace(setup.scope,cohort=cohort,deferred=(502,"validation / auth_2"))
        for i,name in (*setup.scope.cohort,setup.scope.deferred):
            setup.jobs[i]=setup.jobs[504]|{"id":i,"name":name,"status":"queued","runner_id":0,
                                         "runner_name":None,"conclusion":None}
        setup.complete(503,602)
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fd=os.open(tmp.name,os.O_DIRECTORY|os.O_RDONLY)
        self.addCleanup(os.close,self.fd)
        st=os.fstat(self.fd)
        self.anchors=c.ReviewAnchors(setup.scope,self.fd,(st.st_dev,st.st_ino),os.getuid(),
                                     "1"*64,"2"*64,"3"*64,"4"*64,"5"*64)
        self.capacity={"root_free":60<<30,"fleet_free":200<<30,"thin_pool_free":300<<30,
                       "memory_available":21<<30,"thin_mode":"rw","metadata_bp":400}
        self.guest_present=False
        self.runner_absence=True
        self.custody=True
        self.observer=c.RootObservers(self.anchors,lambda:(setup.run,setup.scope.workflow_blob,list(setup.jobs.values())),
            lambda:[x.resource for x in setup.proofs.values()],
            lambda r:next(x.sealed_archive for x in setup.proofs.values() if x.resource["id"]==r),
            lambda:setup.markers,self.read_idle,lambda _rows:self.custody,
            lambda _id,_name:self.runner_absence,lambda:10000)

    def read_idle(self):
        if self.guest_present: raise c.CoordinatorRefused("native guest still running")
        return self.capacity

    def mark(self,**extra):
        fd=os.open(self.anchors.claim_name(),os.O_WRONLY|os.O_EXCL|os.O_CREAT,0o400,dir_fd=self.fd)
        with os.fdopen(fd,"wb") as fp:
            fp.write(c.claim.raw({"kind":"durable-single-core-successor-claim","generation":4,
                         "request_sha256":self.anchors.request_sha256(),"scope":c._scope(self.f.scope),"job_id":504}|extra))

    def test_exact_queue_uses_independent_prior_archive_but_does_not_spend(self):
        row=self.observer.queue()
        self.assertEqual((row["job_id"],row["runner_id"],row["status"]),(504,0,"queued"))
        self.assertFalse(os.listdir(self.fd))

    def test_terminal_needs_real_distinct_fd_and_sealed_archive(self):
        self.mark()
        self.f.complete(504,603)
        proof=self.observer.terminal()
        self.assertEqual(proof["runner_id"],603)
        self.assertEqual(proof["claim_sha256"],self.anchors.observed_claim())
        self.assertEqual(len(os.listdir(self.fd)),1)
        with self.assertRaises(c.CoordinatorRefused): self.observer.queue()
        self.runner_absence=False
        with self.assertRaises(c.CoordinatorRefused): self.observer.terminal()
        self.runner_absence=True
        self.guest_present=True
        with self.assertRaises(c.CoordinatorRefused): self.observer.terminal()

    def test_refuse_current_attempt_drift_low_capacity_and_prior_archive_bad(self):
        self.f.jobs[504]["run_attempt"]=2
        with self.assertRaises(ValueError): self.observer.queue()
        self.f.jobs[504]["run_attempt"]=1
        self.capacity["memory_available"]=1
        with self.assertRaises(ValueError): self.observer.queue()
        self.capacity["memory_available"]=21<<30
        self.f.proofs[503]=replace(self.f.proofs[503],sealed_archive={"resource":"0"*32})
        with self.assertRaises(ValueError): self.observer.queue()

    def test_terminal_rejects_mismatched_claim_and_foreign_directory(self):
        self.mark(request_sha256="9"*64)
        self.f.complete(504,603)
        with self.assertRaises(ValueError): self.observer.terminal()
        with self.assertRaises(ValueError):
            replace(self.anchors,claim_dir_identity=(self.anchors.claim_dir_identity[0],1)).require_unspent()

    def test_first_observation_timestamp_cannot_hide_slow_followup(self):
        current=iter((10000,10004,10007))
        row=replace(self.observer,now=lambda:next(current)).queue()
        self.assertEqual(row["seen_at"],10000)
        for bad in (9999,10031):
            later=iter((10000,bad))
            with self.assertRaises(c.CoordinatorRefused):
                replace(self.observer,now=lambda:next(later)).queue()

    def test_get_adapter_never_executes_write_methods(self):
        api=c.ReadOnlyGitHub(Path("/fixture/gh"),"0"*64,123,123,(),self.f.scope.repository)
        with self.assertRaises(ValueError): api("POST","/repos/fixture-owner/fixture-repo/actions/runners")
