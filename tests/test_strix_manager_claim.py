"""Real Linux FLOCK and kernel credentials; disposable files only."""
import fcntl
import os
from pathlib import Path
import socket
import tempfile
import unittest
from tools import strix_manager_claim as gate


class ManagerClaimTests(unittest.TestCase):
    def test_contention_does_not_consume_and_same_holder_admits_once(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"manager.lock"
            marker=Path(folder)/"claim.json"
            path.touch(mode=0o600)
            identity=gate.manager_identity(path)
            pin="a"*64
            def mark():
                with marker.open("xb") as handle:
                    handle.write(b"one exact synthetic claim")
                return "b"*64
            def observe(lock_parent):
                shared,worker=gate.channel_pair()
                with shared,worker,path.open("ab") as busy:
                    if lock_parent: fcntl.flock(busy,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    pid=os.fork()
                    if pid==0:
                        try:
                            shared.close()
                            busy.close()
                            with path.open("ab") as owned:
                                fcntl.flock(owned,fcntl.LOCK_EX|fcntl.LOCK_NB)
                                ack=gate.check_before_admission(worker,pin,timeout=5)
                                if ack!="b"*64: os._exit(4)
                                os._exit(0)
                        except BlockingIOError: os._exit(31)
                        except BaseException: os._exit(5)
                    worker.close()
                    args=dict(pid=pid,uid=os.getuid(),gid=os.getgid(),path=path,expected=identity,
                              scope_digest=pin,create_claim=mark,timeout=5)
                    try:
                        if lock_parent:
                            with self.assertRaisesRegex(gate.Refused,"missing"):
                                gate.authorizes(shared,**args)
                        else:
                            self.assertEqual(gate.authorizes(shared,**args),"b"*64)
                    finally:
                        _,status=os.waitpid(pid,0)
                    self.assertEqual(os.waitstatus_to_exitcode(status),31 if lock_parent else 0)
            observe(True)
            self.assertFalse(marker.exists())
            observe(False)
            self.assertEqual(marker.read_bytes(),b"one exact synthetic claim")
            with path.open("ab") as probe:
                fcntl.flock(probe,fcntl.LOCK_EX|fcntl.LOCK_NB)

    def test_kernel_peer_cannot_claim_without_actual_manager_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"manager.lock"; path.touch(mode=0o600)
            identity=gate.manager_identity(path); plan="a"*64
            a,b=gate.channel_pair()
            def forbidden():
                self.fail("claim consumed without expected FLOCK")
            with a,b:
                pid=os.fork()
                if pid==0:
                    try:
                        a.close()
                        b.sendall(gate.raw({"gate":"held-manager-lock","plan_sha256":plan}))
                        while b.recv(1024): pass
                    except OSError: pass
                    os._exit(0)
                b.close()
                with self.assertRaisesRegex(gate.Refused,"kernel does not show"):
                    gate.authorizes(a,pid=pid,uid=os.getuid(),gid=os.getgid(),path=path,
                                  expected=identity,scope_digest=plan,create_claim=forbidden,timeout=5)
                a.close()
                os.waitpid(pid,0)

    def test_exit_before_ownership_verification_refuses_without_claim(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"manager.lock";path.touch()
            pid=None
            a,b=gate.channel_pair()
            with a,b:
                pid=os.fork()
                if pid==0:
                    a.close()
                    with path.open("ab") as lock:
                        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                        b.sendall(gate.raw({"gate":"held-manager-lock","plan_sha256":"a"*64}))
                    b.close()
                    os._exit(0)
                b.close()
                os.waitpid(pid,0)  # verified exit; the earlier packet can still be buffered
                with self.assertRaisesRegex(gate.Refused,"kernel does not show"):
                    gate.authorizes(a,pid=pid,uid=os.getuid(),gid=os.getgid(),path=path,
                        expected=gate.manager_identity(path),scope_digest="a"*64,timeout=5,
                        create_claim=lambda:self.fail("dead worker consumed claim"))

    def test_death_after_kernel_check_before_ack_is_ambiguous_and_spent(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); path=root/"manager.lock";path.touch()
            marker=root/"claim"
            a,b=gate.channel_pair()
            read,write=os.pipe()
            with a,b:
                pid=os.fork()
                if pid==0:
                    a.close();os.close(write)
                    with path.open("ab") as lock:
                        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                        b.sendall(gate.raw({"gate":"held-manager-lock","plan_sha256":"a"*64}))
                        os.read(read,1) # deliberately die after supervisor checked kernel
                    b.close()
                    os._exit(0)
                b.close();os.close(read)
                def durable_marker():
                    os.write(write,b"x")
                    os.close(write)
                    os.waitpid(pid,0)
                    with marker.open("xb") as out:
                        out.write(b"permanently spent")
                    return "b"*64
                with self.assertRaises(BrokenPipeError):
                    gate.authorizes(a,pid=pid,uid=os.getuid(),gid=os.getgid(),path=path,
                                    expected=gate.manager_identity(path),scope_digest="a"*64,
                                    create_claim=durable_marker,timeout=5)
            self.assertEqual(marker.read_bytes(),b"permanently spent")

    def test_stale_named_lock_or_process_not_equivalent(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/"manager.lock";p.touch()
            ident=gate.manager_identity(p)
            with p.open("ab") as f:
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                rows=Path("/proc/locks").read_text()
                self.assertTrue(gate.kernel_has_lock(os.getpid(),ident,rows))
                self.assertFalse(gate.kernel_has_lock(os.getpid()+1,ident,rows))
                moved=p.with_name("old.lock");p.rename(moved);p.touch()
                self.assertNotEqual(gate.manager_identity(p),ident)
                self.assertFalse(gate.kernel_has_lock(os.getpid(),gate.manager_identity(p),rows))
