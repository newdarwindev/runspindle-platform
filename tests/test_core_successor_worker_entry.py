"""Source-only proof of exact pre-reservation worker integration, using synthetic reads."""
from dataclasses import replace
import fcntl
from hashlib import sha256
import inspect
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from tools import core_successor_worker_entry as entry


class WorkerEntryTests(TestCase):
    def setUp(self):
        d=TemporaryDirectory()
        self.addCleanup(d.cleanup)
        root=Path(d.name)
        manager=root/"manager"
        custody=root/"custody"
        manager.touch()
        custody.touch()
        sc=entry.scope
        jobs=sorted(sc.JOBS)
        self.pins=entry.WorkerPins(
            "a"*64,"b"*64,"c"*64,"d"*64,"e"*64,"f"*64,jobs[0],700,99,701,
            custody,tuple(entry.gate.manager_identity(custody)),
            manager,tuple(entry.gate.manager_identity(manager)),
        )
        self.bound={"kind":"external-core-successor-first-quality-launch","generation":4,
                    "job_id":jobs[1],"job_name":"validation / quality","scope":{
                        "repository":sc.REPOSITORY,"run_id":sc.RUN,"attempt":sc.ATTEMPT,
                        "head_sha":sc.HEAD,"workflow_blob":sc.WORKFLOW_BLOB,"image_sha256":"a"*64,
                    },"escrow_sha256":"b"*64,"installed_manifest_sha256":"a"*64,
                    "interpreter_sha256":"b"*64,"spent_before_sha256":"c"*64,"guard":sc.GUARD}
        self.body=self.payload()
        self.run={"id":sc.RUN,"run_attempt":sc.ATTEMPT,"head_sha":sc.HEAD,"head_branch":sc.BRANCH,
                  "workflow_id":sc.WORKFLOW,"event":"push"}
        self.rows=[]
        for i,name in (sc.JOBS|{sc.SPENT_JOB:"validation / auth_2",99:"validation / component"}).items():
            terminal=i in (99,self.pins.historical_canary_job_id)
            self.rows.append({"id":i,"name":name,"head_sha":sc.HEAD,"run_attempt":sc.ATTEMPT,
                              "run_id":sc.RUN,"runner_id":(701 if i==99 else 700) if terminal else 0,
                              "runner_name":"fixture" if terminal else None,
                              "status":"completed" if terminal else "queued",
                              "conclusion":"success" if terminal else None})
        self.inventory=[r for r in self.rows if r["status"]=="queued"]
        self.capacity=Mock(return_value={
            "available_memory":20<<30,"root_free":50<<30,"filesystem_free":200<<30,
            "pool_free":200<<30,"pool_metadata_percent":4.0,
        })
        self.transition=SimpleNamespace(gate=SimpleNamespace(expected_selector_sha256="c"*64, accept_authenticated_ack=Mock()))

    def payload(self,bound=None):
        bound=self.bound if bound is None else bound
        sha=sha256(entry.gate.raw({
            "action":"exact-first-quality-only","approval":self.pins.launch_approval_sha256,
            "escrow":self.pins.new_escrow_sha256,"scope":bound,
        })).hexdigest()
        return entry.gate.raw({"request_sha256":sha,"scope":bound})

    def test_only_exact_new_quality_and_bound_request_allowed(self):
        entry._bound_input(self.body,self.pins)
        sc=entry.scope
        for change in ({"generation":3},{"job_id":sc.SPENT_JOB},{"job_id":self.pins.historical_canary_job_id},
                       {"scope":self.bound["scope"]|{"head_sha":"0"*40}}):
            with self.subTest(change=change), self.assertRaises(entry.WorkerRefused):
                entry._bound_input(self.payload(self.bound|change),self.pins)
        with self.assertRaises(entry.WorkerRefused):
            entry._bound_input(self.body,replace(self.pins,new_selector_sha256="d"*64))

    def test_exact_predecessor_and_remaining_queue_required(self):
        sc=entry.scope
        self.assertEqual(entry.verify_unassigned_prefix(self.bound,self.pins,self.run,sc.WORKFLOW_BLOB,
                                                       self.rows,self.inventory)["id"],self.bound["job_id"])
        with self.assertRaises(entry.WorkerRefused):
            entry.verify_unassigned_prefix(self.bound,self.pins,self.run,sc.WORKFLOW_BLOB,
                                           self.rows,self.inventory[:-1])
        for row in self.rows:
            if row["id"] == self.pins.historical_canary_job_id:
                row["runner_id"] += 1
        with self.assertRaises(entry.WorkerRefused):
            entry.verify_unassigned_prefix(self.bound,self.pins,self.run,sc.WORKFLOW_BLOB,
                                           self.rows,self.inventory)

    def test_e3_gate_cannot_be_handed_to_e4_worker(self):
        with patch.object(entry.worker,"custody_gate_module",
                          return_value=SimpleNamespace(AUTHORITY_GENERATION=3)):
            with self.assertRaises(entry.WorkerRefused):
                entry._check_transition(self.transition,self.pins)

    def test_private_handoff_only_joins_the_same_job_and_approval(self):
        from tools import core_successor_provider_binding as provider
        bound,request=entry._bound_input(self.body,self.pins)
        self.transition.gate.approved_job_id=bound["job_id"]
        self.transition.gate.launch_approval_sha256=self.pins.launch_approval_sha256
        with (patch.object(provider,"bind_worker_handoff",return_value=self.transition) as bind,
              patch.object(entry,"run_exact_first_quality",return_value=0) as worker):
            self.assertEqual(entry.run_private_handoff_first_quality(
                "fixture-channel",7,self.body,self.pins,"provider","maintenance","selectors",self.capacity,
            ),0)
            bind.assert_called_once_with("fixture-channel",7,request,"provider","maintenance","selectors")
            worker.assert_called_once_with("fixture-channel",self.body,self.pins,self.transition,self.capacity)
            for field,value in (("approved_job_id",bound["job_id"]+1),("launch_approval_sha256","9"*64)):
                original=getattr(self.transition.gate,field)
                setattr(self.transition.gate,field,value)
                try:
                    with self.assertRaises(entry.WorkerRefused):
                        entry.run_private_handoff_first_quality(
                            "fixture-channel",7,self.body,self.pins,"provider","maintenance","selectors",self.capacity,
                        )
                finally:
                    setattr(self.transition.gate,field,original)
            self.assertEqual(worker.call_count,1)

    def test_real_worker_source_calls_gate_after_state_lock_before_guest_reservation(self):
        source=inspect.getsource(entry.worker.run)
        pos_lock=source.index("else state.lock()")
        pos_gate=source.index("serial_claim_gate()",pos_lock)
        # Direct admission then enters the image-bound reservation helper.
        pos_guest=source.index("create_direct_guest(",pos_gate)
        self.assertLess(pos_lock,pos_gate)
        self.assertLess(pos_gate,pos_guest)

    def test_worker_binding_reobserves_under_real_correct_locks_before_ack(self):
        trace=[]
        def snapshot(*_args):
            trace.append("independent-queue")
            return self.run,entry.scope.WORKFLOW_BLOB,self.rows

        def simulate(args,*,core_transition,serial_claim_gate):
            self.assertEqual(args.job_id,self.bound["job_id"])
            self.assertIs(core_transition,self.transition)
            with self.pins.custody_path.open("a") as first, self.pins.manager_path.open("a") as second:
                fcntl.flock(first,fcntl.LOCK_SH|fcntl.LOCK_NB)
                fcntl.flock(second,fcntl.LOCK_EX|fcntl.LOCK_NB)
                trace.append("locked")
                serial_claim_gate()
                trace.append("fixture-reservation")
            return 0

        def ack(*_args):
            trace.append("root-ack")
            return "0"*64

        with (
            patch.object(entry.v1_provenance,"require_root_channel",
                         side_effect=lambda fd: entry.os.close(fd)),
            patch.object(entry,"_check_transition"),
            patch.object(entry,"_observation",side_effect=snapshot),
            patch.object(entry.scope,"prepare_child"),
            patch.object(entry.gate,"check_before_admission",side_effect=ack),
            patch.object(entry.worker,"run",side_effect=simulate),
        ):
            import socket
            left,right=socket.socketpair()
            with left,right:
                self.assertEqual(entry.run_exact_first_quality(left,self.body,self.pins,
                                                               self.transition,self.capacity),0)
        self.assertEqual(trace,["independent-queue","locked","independent-queue","root-ack",
                                "fixture-reservation"])
        self.assertEqual(self.capacity.call_count,2)
        self.transition.gate.accept_authenticated_ack.assert_called_once_with(
            entry._bound_input(self.body,self.pins)[1], "0"*64
        )

    def test_missing_or_wrong_locks_cannot_forge_ack(self):
        for first,second in ((fcntl.LOCK_EX,fcntl.LOCK_EX),(fcntl.LOCK_SH,fcntl.LOCK_SH)):
            with self.subTest(first=first, second=second):
                with self.pins.custody_path.open("a") as a, self.pins.manager_path.open("a") as b:
                    fcntl.flock(a,first|fcntl.LOCK_NB)
                    fcntl.flock(b,second|fcntl.LOCK_NB)
                    self.assertFalse(entry._held_by_self(self.pins))
        self.assertFalse(entry._held_by_self(self.pins))
