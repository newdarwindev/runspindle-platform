"""No actuation: exact next job, no-activation stop, durable first marker."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import strix_core_epoch2_supervisor as sup
from tools import strix_core_serial_route as s


class Epoch2Tests(unittest.TestCase):
    def fixture(self):
        run=dict(id=s.RUN,run_attempt=1,workflow_id=s.WORKFLOW,head_sha=s.HEAD,head_branch=s.BRANCH,event="push")
        jobs=[dict(id=i,name=n,run_attempt=1,head_sha=s.HEAD,run_id=s.RUN,status="queued",runner_id=0)
              for i,n in (s.JOBS|{s.SPENT_JOB:"validation / auth_2"}).items()]
        claim=s.canonical({"approval_sha256":s.SPENT_PLAN_SHA,"scope":{k:v for k,v in s.COHORT.items()
                 if k!="job_ids"}|dict(job_id=s.SPENT_JOB,name="validation / auth_2",
                 workflow_blob=s.WORKFLOW_BLOB,head_branch=s.BRANCH)})
        return run,jobs,claim

    def test_exact_automatic_first_never_advances(self):
        run,jobs,claim=self.fixture()
        self.assertEqual(sup.first(run,jobs,jobs,claim),sup.TARGET)
        no_target=[x for x in jobs if x["id"]!=sup.TARGET]
        with self.assertRaisesRegex(s.Refused,"first automatic"):
            sup.first(run,no_target,no_target,claim)
        with self.assertRaises(s.Refused):
            sup.first(run|{"id":s.RUN+1},jobs,jobs,claim)

    def test_first_claim_cannot_repeat_and_prior_is_preserved(self):
        with TemporaryDirectory() as path:
            root=Path(path)
            old=root/"old-claim"; old.write_bytes(b"original bytes")
            one=sup.mark_once(root,"a"*64,sup.TARGET)
            with self.assertRaisesRegex(s.Refused,"already consumed"):
                sup.mark_once(root,"b"*64,sup.TARGET)
            self.assertEqual(old.read_bytes(),b"original bytes")
            self.assertEqual(len(one),64)
            self.assertIn(b'"job_id":149039842000',(root/sup.HELD.name).read_bytes())

    def test_no_activation_stops_before_child_and_claim(self):
        with patch.object(sup,"installation",side_effect=s.Refused("no approved epoch-2 activation")), \
             patch.object(sup.os,"geteuid",return_value=0), \
             patch.object(sup,"child") as child,patch.object(sup,"mark_once") as mark:
            with self.assertRaisesRegex(s.Refused,"no approved"):
                sup.supervise("a"*64)
        child.assert_not_called()
        mark.assert_not_called()
