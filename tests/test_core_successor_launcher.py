"""Launcher closure and durable handoff exercised with a synthetic descendant process."""
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from tools import core_successor_issuer as escrow
from tools import core_successor_launcher as launcher
from tools import strix_manager_claim as gate


class SeparateLaunchTests(TestCase):
    def setUp(self):
        self.scope = {"repository": "fixture/owner", "run_id": 177, "attempt": 1,
                      "head_sha": "a"*40, "workflow_blob": "b"*40, "image_sha256": "c"*64}
        self.guard = {"max_parallel": 1, "memory_limit_bytes": 7*(1<<30), "runtime_max_seconds": 1500}
        self.contents = {f: f"fixture closed bytes {f}".encode() for f in launcher._REQUIRED_CODE}
        self.contents.update({"tools/runner_fleet/extra_import.py": b"fixture transitive import"})
        self.files = {k: launcher._sha(v) for k,v in self.contents.items()}
        f = self.files
        self.escrow = {
            "kind":"private-core-successor-issued-escrow-no-launch-authority",
            "generation":4,"job_id":800,"scope":self.scope,
            "issuer_sha256":f["tools/core_successor_issuer.py"],"old_spent_sha256":"d"*64,
            "source_sha256":{
                "launcher.py":f["worker_entry.py"],"worker.py":f["tools/strix_pilot.py"],
                "custody.py":f["tools/core_custody_epoch4/custody_transition_gate.py"],
                "host_helper.py":f["tools/runner_fleet/host_helper.py"],
                "issuer.py":f["tools/core_successor_issuer.py"],"route.json":f["fleet/direct-routes.json"],
            },"approval_sha256":"e"*64,"policy_sha256":"f"*64,
            "preflight_sha256":"0"*64,"execution_authority":False,
        }

    def bindings(self, *, issue=None, approved=None, files=None):
        old = gate.raw(self.escrow if issue is None else issue)
        manifest = gate.raw({"schema_version":1,"files":self.files if files is None else files})
        approval={
            "kind":"external-core-successor-first-quality-launch", "generation":4, "job_id":800,
            "job_name":"validation / quality","scope":self.scope,"escrow_sha256":launcher._sha(old),
            "installed_manifest_sha256":launcher._sha(manifest),"interpreter_sha256":"1"*64,
            "spent_before_sha256":"d"*64,"guard":self.guard,
        }
        raw=gate.raw(approval if approved is None else approval | approved)
        pins=launcher.DetachedLaunchPins(
            (11,22),(11,23),launcher._sha(raw),launcher._sha(old),launcher._sha(manifest),
            "1"*64,"d"*64,800,os.getuid() or 1000,os.getgid() or 1000,(1000,),
            Path("/fixture/custody"),(1,2,3,4,5),Path("/fixture/manager"),(1,3,3,4,5),
        )
        return pins,raw,old,manifest

    def test_issue_escrow_or_old_approval_never_launches(self):
        args=self.bindings()
        bound,manifest=launcher.bind_launch(*args)
        self.assertEqual(bound["job_name"],"validation / quality")
        self.assertEqual(manifest,self.files)
        with self.assertRaises(launcher.LaunchRefused):
            launcher.bind_launch(args[0],args[2],args[2],args[3])
        for change in ({"generation":3},{"job_id":801},{"job_name":"validation / auth_2"},
                       {"guard":self.guard|{"max_parallel":2}}):
            with self.assertRaises(launcher.LaunchRefused):
                launcher.bind_launch(*self.bindings(approved=change))

    def test_old_or_wrong_rebound_source_pins_are_denied(self):
        for change in ({"old_spent_sha256":"e"*64},{"scope":self.scope|{"head_sha":"0"*40}},
                       {"execution_authority":True}):
            with self.assertRaises(launcher.LaunchRefused):
                launcher.bind_launch(*self.bindings(issue=self.escrow|change))
        files={k:v for k,v in self.files.items() if k!="tools/core_successor_issuer.py"}
        with self.assertRaises(launcher.LaunchRefused):
            launcher.bind_launch(*self.bindings(files=files))
        with self.assertRaises(launcher.LaunchRefused):
            launcher.bind_launch(*self.bindings(files=self.files|{"worker_entry.py":"0"*64}))

    def test_transitive_closed_import_tree_refuses_extra_alias_missing_and_changed_bytes(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            for key, raw in self.contents.items():
                leaf=root/key
                leaf.parent.mkdir(parents=True,exist_ok=True)
                leaf.write_bytes(raw)
                leaf.chmod(0o444)
            directories=[p for p in root.rglob("*") if p.is_dir()] + [root]
            for p in directories:
                p.chmod(0o555)
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try:
                st=root.stat()
                args={"identity":(st.st_dev,st.st_ino),"owner":os.getuid(),"immutable":False}
                launcher.verify_closed_tree(fd,self.files,**args)
                package=root/"tools/runner_fleet"
                package.chmod(0o755)
                extra=package/"unreviewed.py"
                extra.write_bytes(b"not approved")
                package.chmod(0o555)
                with self.assertRaises(launcher.LaunchRefused):
                    launcher.verify_closed_tree(fd,self.files,**args)
                package.chmod(0o755)
                extra.unlink()
                expected=package/"extra_import.py"
                expected.unlink()
                expected.symlink_to(root/"worker_entry.py")
                package.chmod(0o555)
                with self.assertRaises(OSError):
                    launcher.verify_closed_tree(fd,self.files,**args)
                package.chmod(0o755)
                expected.unlink()
                package.chmod(0o555)
                with self.assertRaises(launcher.LaunchRefused):
                    launcher.verify_closed_tree(fd,self.files,**args)
                package.chmod(0o755)
                expected.write_bytes(b"different import bytes")
                expected.chmod(0o444)
                package.chmod(0o555)
                with self.assertRaises(launcher.LaunchRefused):
                    launcher.verify_closed_tree(fd,self.files,**args)
            finally:
                os.close(fd)
                for p in directories:
                    p.chmod(0o755)

    def test_declared_operational_lock_modes_cannot_be_widened(self):
        orig=self.bindings()
        for changes in ({"custody_mode":"WRITE"},{"manager_mode":"READ"}):
            with self.assertRaises(launcher.LaunchRefused):
                launcher.bind_launch(replace(orig[0],**changes),*orig[1:])

    def test_non_root_public_entry_refuses_before_workspace_or_observer(self):
        with self.assertRaises(launcher.LaunchRefused):
            launcher.run_reviewed_first_quality(-1,-1,self.bindings()[0],None,None,epoch_clock=None)

    def test_exact_queue_head_capacity_and_terminal_drift_fail_closed(self):
        bound,_=launcher.bind_launch(*self.bindings())
        observe={
            "job_id":800,"job_name":"validation / quality","scope":self.scope,
            "status":"queued","runner_id":0,"seen_at":1000,"guard":self.guard,
            "custody_state":"verified","idle_count":0,
            "capacity":{"root_free":50<<30,"fleet_free":200<<30,"thin_pool_free":200<<30,
                "memory_available":20<<30,"thin_mode":"rw","metadata_bp":400},
        }
        launcher._verify_queue_readback(observe,bound,1001)
        for drift in (
            {"runner_id":9},{"scope":self.scope|{"workflow_blob":"0"*40}},{"seen_at":900},
            {"capacity":observe["capacity"]|{"thin_pool_free":1}},
        ):
            with self.assertRaises(launcher.LaunchRefused):
                launcher._verify_queue_readback(observe|drift,bound,1001)
        passed={"job_id":800,"scope":self.scope,"claim_sha256":"2"*64,"terminal":"success",
                "runner_id":901,"ledger_runner_id":901,"guest_stopped":True,
                "payload_disposed":True,"runner_removed":True,"sealed_custody_verified":True}
        self.assertEqual(launcher._terminal(passed,bound,"2"*64)["runner_id"],901)
        for change in ({"runner_id":902},{"runner_removed":False},{"terminal":"failure"}):
            with self.assertRaises(launcher.LaunchRefused):
                launcher._terminal(passed|change,bound,"2"*64)

    def test_actual_adapter_dual_kernel_handoff_no_replace_and_independent_terminal(self):
        args=self.bindings()
        bound,_=launcher.bind_launch(*args)
        self.assertNotEqual(os.getuid(),0,"run actual fixture as a non-root user")
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            custody=root/"custody"
            manager=root/"manager"
            custody.touch()
            manager.touch()
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try:
                pins=replace(args[0],custody_path=custody,
                             custody_identity=tuple(gate.manager_identity(custody)),
                             manager_path=manager,manager_identity=tuple(gate.manager_identity(manager)))
                request=launcher._sha(gate.raw({"fixture_only":True,"bound":bound}))
                command = (
                    "import os,sys,fcntl,socket; "
                    "from tools import strix_manager_claim as gate; "
                    "f=os.open(sys.argv[1],os.O_RDWR); g=os.open(sys.argv[2],os.O_RDWR); "
                    "fcntl.flock(f,getattr(fcntl,sys.argv[5])); fcntl.flock(g,getattr(fcntl,sys.argv[6])); "
                    "p=socket.socket(fileno=int(sys.argv[3])); "
                    "gate.check_before_admission(p,sys.argv[4],timeout=3); p.close()"
                )
                def handoff(custody_mode="LOCK_SH",manager_mode="LOCK_EX"):
                    parent,peer=gate.channel_pair()
                    with parent,peer:
                        child=subprocess.Popen([sys.executable,"-B","-c",command,str(custody),
                                                str(manager),str(peer.fileno()),request,custody_mode,manager_mode],
                                               pass_fds=(peer.fileno(),),stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL)
                        peer.close()
                        try:
                            return launcher._kernel_handoff(parent,pins,pid=child.pid,request_sha256=request,
                                mark=lambda:escrow._publish(fd,"fixture-consumed.json",
                                                           {"request_sha256":request},
                                                           uid=os.getuid(),device=root.stat().st_dev))
                        finally:
                            parent.close()
                            child.wait(timeout=5)
                for custody_mode, manager_mode in (("LOCK_EX","LOCK_EX"),("LOCK_SH","LOCK_SH")):
                    with self.subTest(custody=custody_mode,manager=manager_mode), self.assertRaises(ValueError):
                        handoff(custody_mode,manager_mode)
                    self.assertFalse((root/"fixture-consumed.json").exists())
                claim=handoff()
                with self.assertRaises(FileExistsError):
                    handoff()
                saved=escrow._read_file(fd,"fixture-consumed.json",uid=os.getuid(),
                                        device=root.stat().st_dev,immutable=False)
                self.assertEqual(launcher._sha(saved),claim)
                complete={"job_id":800,"scope":self.scope,"claim_sha256":claim,"terminal":"success",
                          "runner_id":901,"ledger_runner_id":901,"guest_stopped":True,
                          "payload_disposed":True,"runner_removed":True,"sealed_custody_verified":True}
                self.assertEqual(launcher._terminal(complete,bound,claim)["runner_id"],901)
            finally:
                os.close(fd)
