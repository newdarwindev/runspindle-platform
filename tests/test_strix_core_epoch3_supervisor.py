"""Actual epoch-3 supervisor, marker and Linux flock, with fixture child code.

The only substitutions are the frozen read-only selection/installation
observations and actual child program. No approved live plan or work path
is used. The subprocess and kernel peer/manager lock remain genuine.
"""
import fcntl
import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as A
from unittest import TestCase
from unittest.mock import patch

from tools import strix_core_epoch3_supervisor as e
from tools import strix_manager_claim as gate


class NewEpochTests(TestCase):
    def prior_marker(self):
        raw=e.scope.canonical({"epoch":2,"run_id":e.scope.RUN,"attempt":e.scope.ATTEMPT,
             "job_id":e.TARGET,"plan_sha256":e.E2_PLAN_SHA,"prior_claim_sha256":e.scope.SPENT_CLAIM_SHA})
        self.assertEqual(hashlib.sha256(raw).hexdigest(),e.E2_PRIOR_SHA)
        e.previous_no_authority(raw)
        return raw

    def test_genuine_wrapper_separates_prior_authority_and_real_temp_locks(self):
        fixture_child=r"""
import fcntl,json,os,sys,socket
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from tools import strix_manager_claim as gate
from tools import strix_core_one_job as old
gatefd=int(sys.argv[3]);old.require_root_channel(os.dup(gatefd)) if os.getuid()==0 else None
plan=json.loads(sys.stdin.buffer.read())["plan"]
with Path(sys.argv[2]).open("ab") as real_manager:
    fcntl.flock(real_manager,fcntl.LOCK_EX|fcntl.LOCK_NB)
    with socket.socket(fileno=gatefd) as channel:
        gate.check_before_admission(channel,sys.argv[4],timeout=5)
        Path(sys.argv[5]).write_text("only fixture code after root ACK")
"""
        with TemporaryDirectory() as td:
            root=Path(td); e1=root/"epoch1"; e2=root/"epoch2"; e3=root/"epoch3"
            for x in (e1,e2,e3):x.mkdir(mode=0o700)
            manager=root/"manager.lock"; manager.touch(mode=0o600)
            prior=e2/"automatic-first-consumed.json"; prior.write_bytes(self.prior_marker()); prior.chmod(0o400)
            first=e1/"attempt-consumed.json"
            claim=e.scope.canonical({"approval_sha256":e.scope.SPENT_PLAN_SHA,
                "scope":{k:v for k,v in e.scope.COHORT.items() if k!="job_ids"}|
                {"job_id":e.scope.SPENT_JOB,"name":"validation / auth_2","workflow_blob":e.scope.WORKFLOW_BLOB,
                 "head_branch":e.scope.BRANCH}})
            first.write_bytes(claim); first.chmod(0o400)
            end=root/"synthetic-admission"
            target=e3/e.HELD.name
            plan={"manager_lock_identity":gate.manager_identity(manager)}
            plan_id="a"*64
            real_spawn=subprocess.Popen
            read_pin=e.custody.read_pin
            uid,gid=os.geteuid(),os.getegid()
            captured=[]
            def frozen_install(_):
                if target.exists(): raise e.scope.Refused("epoch-3 first attempt already consumed")
                return plan
            def spawn(argv,**kw):
                self.assertEqual(argv,[ "/usr/bin/python3","-I","-B",str(e.SCRIPT),"launch",argv[-1]])
                self.assertEqual((kw["user"],kw["group"],kw["extra_groups"]),(uid,gid,[gid]))
                self.assertEqual(kw["pass_fds"],(int(argv[-1]),))
                captured.append(argv)
                return real_spawn([sys.executable,"-I","-B","-c",fixture_child,
                   str(Path(__file__).resolve().parents[1]),str(manager),argv[-1],plan_id,str(end)],
                   stdin=kw["stdin"],pass_fds=kw["pass_fds"],env=kw["env"],cwd=kw["cwd"],
                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            with patch.multiple(e,ROOT=e3,HELD=target,MANAGER=manager,OLD_CLAIM=first,E2_PRIOR=prior), \
                 patch.object(e,"installation",side_effect=frozen_install), \
                 patch.object(e.custody,"read_pin",side_effect=lambda p,d:read_pin(p,d,owner=uid,trust_root=root)), \
                 patch.object(e,"child",return_value=A(stdout=e.scope.canonical({"job_id":e.TARGET}))), \
                 patch.object(e.os,"geteuid",return_value=0), \
                 patch.object(e.pwd,"getpwnam",return_value=A(pw_dir=td,pw_name="fixture",pw_uid=uid,pw_gid=gid)), \
                 patch.object(e.grp,"getgrnam",return_value=A(gr_gid=gid)), \
                 patch.object(e.subprocess,"Popen",side_effect=spawn):
                with manager.open("ab") as hold:
                    fcntl.flock(hold,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    with self.assertRaisesRegex(gate.Refused,"missing"):
                        e.supervise(plan_id)
                    self.assertFalse(target.exists())
                    self.assertFalse(end.exists())
                self.assertEqual(e.supervise(plan_id),0)
                self.assertIn(b'"epoch":3',target.read_bytes())
                self.assertIn(e.E2_PRIOR_SHA.encode(),target.read_bytes())
                self.assertTrue(end.exists())
                self.assertEqual(gate.manager_identity(manager)[1],manager.stat().st_ino)
                self.assertNotEqual((e3/"supervisor.lock").stat().st_ino,manager.stat().st_ino)
                with self.assertRaisesRegex(e.scope.Refused,"already consumed"):
                    e.supervise(plan_id)
                self.assertEqual(len(captured),2)
            self.assertEqual(prior.read_bytes(),self.prior_marker())
            self.assertEqual(first.read_bytes(),claim)

    def test_exact_predecessor_does_not_grant_launch_without_e3(self):
        with patch.object(e,"installation",side_effect=e.scope.Refused("no approved epoch-3 activation")), \
             patch.object(e.os,"geteuid",return_value=0),patch.object(e,"child") as child, \
             patch.object(e,"launch_locked") as launch:
            e.previous_no_authority(self.prior_marker())
            with self.assertRaisesRegex(e.scope.Refused,"no approved epoch-3"):
                e.supervise("0"*64)
        child.assert_not_called()
        launch.assert_not_called()
