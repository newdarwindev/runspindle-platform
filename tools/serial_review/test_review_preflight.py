import unittest
from dataclasses import replace
from review_preflight import *

class Preflight(unittest.TestCase):
    def setUp(self):
        self.prior = Identity(REPOSITORY, 48514187992, 1, 2, "a"*40, "b"*64)
        self.next = replace(self.prior, attempt=2)
        self.plan = Plan(self.prior, HOST, (("A", ("linux", "self-hosted")), ("B", ("self-hosted",)), ("C", ("self-hosted",))), ("B",),
                         tuple((r, str(i)*64) for i,r in enumerate(sorted(ROLES))), "e"*64)
        self.old = Observation(self.prior, "completed", "cancelled")
        self.before = Evidence(HOST, self.old, self.old, "verified_absent", (), (801,802), False)
        self.job = Job(self.next, 901, "A", ("linux", "self-hosted"), "queued", None)
        self.after = replace(self.before, next_state="materialized",
                             latest=Observation(self.next, "queued", None),
                             jobs=(self.job, replace(self.job, name="B", job_id=902,
                                                   labels=("self-hosted",)), replace(self.job, name="C", job_id=903,
                                                   labels=("self-hosted",))), jobs_complete=True,
                             prior_job_ids=(801,802))
    def run_phase(self, phase, plan, evidence, **override):
        checks = dict(verify_approval=lambda p:p==self.plan,
                      verify_artifact=lambda y:y in self.plan.artifacts,
                      verify_bundle=lambda p:p==self.plan)
        return preflight(phase, plan, evidence, **(checks|override))
    def reject(self, p=None, e=None, phase="after_materialization", **overrides):
        with self.assertRaises(Refused):
            self.run_phase(phase, p or self.plan, e or self.after, **overrides)
    def test_normal(self):
        self.assertEqual(self.run_phase("before_dispatch", self.plan, self.before), Receipt("before_dispatch", self.next, ()))
        self.assertEqual(self.run_phase("after_materialization", self.plan, self.after),
                         Receipt("after_materialization", self.next, (("A",901),("B",902),("C",903))))
    def test_approval(self):
        for answer in (None, False, 1):
            self.reject(verify_approval=lambda p: answer)
        self.reject(p=replace(self.plan, approval_sha256=""))
    def test_bundle(self):
        for role in ROLES:
            self.reject(verify_artifact=lambda item:item[0]!=role)
        self.reject(verify_bundle=lambda p:False)
        self.reject(verify_bundle=lambda p:1/0)
    def test_before_needs_positive_evidence(self):
        for state in ("not_found", "unknown", "transient", "materialized"):
            self.reject(e=replace(self.before, next_state=state), phase="before_dispatch")
        self.reject(e=replace(self.before, latest=self.after.latest), phase="before_dispatch")
        self.reject(e=replace(self.before, prior_job_ids=()), phase="before_dispatch")
    def test_attempt_identity(self):
        for field,wrong in (("workflow_id",9),("workflow_sha256","a"*64),("head_sha","c"*40),
                            ("attempt",3),("repository","other/example"),("run_id",1)):
            latest = replace(self.after.latest, identity=replace(self.next, **{field:wrong}))
            self.reject(e=replace(self.after, latest=latest))
    def test_deferred_absent(self):
        self.assertEqual(self.run_phase("after_materialization", self.plan,
                          replace(self.after, jobs=self.after.jobs[::2])).jobs, (("A",901),("C",903)))
        self.reject(e=replace(self.after, jobs=self.after.jobs[:2])) # B present, required C missing
    def test_after_not_ready(self):
        for state in ("not_found","unknown","transient","verified_absent"):
            self.reject(e=replace(self.after, next_state=state))
        self.reject(e=replace(self.after, jobs_complete=False))
        self.reject(e=replace(self.after, jobs=self.after.jobs[:1]))
        self.reject(e=replace(self.after, prior_job_ids=()))
    def test_host(self):
        self.reject(e=replace(self.after, host="kali-6"))
    def test_labels_names_ids(self):
        for edits in (dict(labels=("linux",)), dict(name="B"), dict(job_id=902),
                      dict(job_id=801), dict(job_id=True), dict(identity=self.prior)):
            self.reject(e=replace(self.after, jobs=(replace(self.job, **edits), self.after.jobs[1])))
    def test_cancelled(self):
        self.reject(e=replace(self.after, latest=replace(self.after.latest, status="completed", conclusion="cancelled")))
        self.reject(e=replace(self.after, jobs=(replace(self.job, status="completed", conclusion="cancelled"), self.after.jobs[1])))

if __name__ == "__main__":
    unittest.main()
