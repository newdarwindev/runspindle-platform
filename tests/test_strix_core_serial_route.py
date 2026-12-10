"""No-network normal-route decision and evidence regression."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch
from tools import strix_core_serial_route as r
from tools.runner_fleet.github_jobs import Route


class SerialScopeTests(TestCase):
    def setUp(self):
        self.core=Route(r.REPOSITORY,r.REPOSITORY_ID,r.WORKFLOW,r.WORKFLOW_BLOB)
        self.host=Route("newdarwindev/runspindle-host",1456479612,417698603,"1"*40)
        self.run=dict(id=r.RUN,run_attempt=r.ATTEMPT,head_sha=r.HEAD,head_branch=r.BRANCH,
                      workflow_id=r.WORKFLOW,event="push")
        self.rows=[dict(id=jid,name=name,status="queued",head_sha=r.HEAD,run_attempt=r.ATTEMPT,runner_id=0)
            for jid,name in (r.JOBS|{r.SPENT_JOB:"validation / auth_2"}).items()]
        self.claim=r.canonical({"approval_sha256":r.SPENT_PLAN_SHA,
            "scope":{k:v for k,v in r.COHORT.items() if k!="job_ids"}|
                {"job_id":r.SPENT_JOB,"name":"validation / auth_2","workflow_blob":r.WORKFLOW_BLOB,
                 "head_branch":r.BRANCH}})
        self.assertTrue(r.spent_scope(self.claim))

    def best(self,routes,cursor,*,exclude=()):
        idx=routes.index(self.core)
        items=[(idx,r.RUN,j["id"]) for j in self.rows]
        return min((x for x in items if x not in exclude),default=None)

    def pick(self,chooser=None,**changes):
        args=dict(run=self.run,workflow_blob=r.WORKFLOW_BLOB,rows=self.rows,claim_raw=self.claim)
        return r.pick_existing(chooser or self.best,[self.host,self.core],0,**(args|changes))

    def test_every_nonspent_job_becomes_first_in_normal_order(self):
        picked=[]
        while len(self.rows)>1:
            s=self.pick()
            self.assertEqual(s.mode,"serial-core")
            jid=s.item[2]
            self.assertEqual(jid,min(j["id"] for j in self.rows if j["id"]!=r.SPENT_JOB))
            picked.append(jid)
            self.rows=[x for x in self.rows if x["id"]!=jid]
        self.assertEqual(picked,sorted(r.JOBS))
        self.assertIsNone(self.pick().item)

    def test_only_spent_exact_id_is_deferred_and_unrelated_decision_preserved(self):
        def chooser(routes,cursor,*,exclude):
            self.assertEqual(exclude,{(1,r.RUN,r.SPENT_JOB)})
            return (0,543,999)
        self.assertEqual(self.pick(chooser),r.Selection("legacy",(0,543,999)))
        for item in ((1,r.RUN,r.SPENT_JOB),(1,r.RUN+1,min(r.JOBS)),(1,r.RUN,999)):
            with self.subTest(item=item), self.assertRaises(r.Refused):
                self.pick(lambda routes,cursor,*,exclude:item)

    def test_drift_refuses_before_discovery(self):
        def forbidden(*_a,**_k):
            self.fail("discovery ran after scope drift")
        for change in ({"run":self.run|{"run_attempt":2}},{"workflow_blob":"0"*40},
          {"claim_raw":b"{}"},{"rows":self.rows+[self.rows[0]|{"id":13}]}):
            with self.subTest(change=change), self.assertRaises(r.Refused):
                self.pick(forbidden,**change)

    def test_packet_is_inert_versioned_and_child_has_explicit_guard(self):
        packet=r.review_packet(self.run,r.WORKFLOW_BLOB,self.rows,self.claim,watcher_sha="1"*64,
            worker_sha="2"*64,bootstrap_sha="3"*64,epoch=2,legacy_receipt_sha="4"*64,host_guard=r.GUARD)
        self.assertIn(b'"defer_job_id":149039841933',packet)
        self.assertIn(b'"runtime_max_seconds":1500',packet)
        opts=dict(route=self.core,run=self.run,workflow_blob=r.WORKFLOW_BLOB,rows=self.rows)
        with patch.object(r.startup,"prepare_worker_startup_imports") as read:
            with self.assertRaises(r.Refused):
                r.prepare_child(None,NS(lane="direct",run_id=r.RUN,job_id=r.SPENT_JOB),**opts,host_guard=r.GUARD)
            args=NS(lane="direct",run_id=r.RUN,job_id=min(r.JOBS))
            with self.assertRaises(r.Refused):
                r.prepare_child(None,args,**opts,host_guard=r.GUARD|{"max_parallel":2})
            self.assertEqual(r.prepare_child(None,args,**opts,host_guard=r.GUARD)["id"],args.job_id)
            read.assert_called_once_with(None)
