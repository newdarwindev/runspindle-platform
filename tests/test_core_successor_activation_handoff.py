import fcntl
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from hashlib import sha256

from tools import core_successor_activation_handoff as handoff
from tools import core_successor_provider_binding as provider
from tools import strix_manager_claim as claim


class SealedActivationHandoff(unittest.TestCase):
    def setUp(self):
        self.raw=claim.raw({"kind":"external-core-successor-versioned-binding","generation":4,
            "old_provenance_selector_sha256":"1"*64,"new_selector_sha256":"2"*64,
            "launch_approval_sha256":"3"*64,"request_sha256":"4"*64,"worker_sha256":"5"*64,
            "state_sha256":"6"*64,"first_quality_job_id":702,"ledger":"/fixture/ledger"})
        self.pins=provider.DetachedProviderPins(sha256(self.raw).hexdigest(),
            "core-successor-epoch4", "1"*64, "2"*64, "3"*64, "4"*64, "5"*64, "6"*64, 702)
        self.packet=handoff._payload(self.pins,self.raw)

    def test_sealed_exact_round_trip_independent_offset(self):
        fd=handoff._make_sealed(self.packet)
        self.addCleanup(os.close,fd)
        os.lseek(fd,5,os.SEEK_SET)
        self.assertEqual(handoff._read(fd,"4"*64,owner=os.getuid()),(self.pins,self.raw))
        for operation in (lambda:os.write(fd,b"x"),lambda:os.ftruncate(fd,0)):
            with self.assertRaises(PermissionError): operation()

    def test_sealed_fd_crosses_isolated_subprocess_without_name_authority(self):
        fd=handoff._make_sealed(self.packet)
        self.addCleanup(os.close,fd)
        script=("import os,sys; sys.path.insert(0,sys.argv[1]); "
                "from tools import core_successor_activation_handoff as w; "
                "p,b=w._read(int(sys.argv[2]),sys.argv[3],owner=os.getuid()); "
                "print(p.approved_job_id)")
        result=subprocess.run(
            [sys.executable,"-I","-S","-B","-c",script,str(Path(__file__).resolve().parents[1]),
             str(fd),"4"*64],capture_output=True,text=True,pass_fds=(fd,),check=True,timeout=10,
        )
        self.assertEqual(result.stdout,"702\n")

    def test_writable_unbound_foreign_and_truncated_refuse(self):
        fd=handoff._make_sealed(self.packet)
        self.addCleanup(os.close,fd)
        for identity,request in ((os.getuid()+1,"4"*64),(os.getuid(),"9"*64)):
            with self.assertRaises(ValueError): handoff._read(fd,request,owner=identity)
        malformed=handoff._make_sealed(self.packet[:-9])
        self.addCleanup(os.close,malformed)
        with self.assertRaises(ValueError): handoff._read(malformed,"4"*64,owner=os.getuid())
        no_seals=os.memfd_create("reviewed-core-activation",os.MFD_ALLOW_SEALING)
        self.addCleanup(os.close,no_seals)
        os.write(no_seals,self.packet)
        fcntl.fcntl(no_seals,fcntl.F_ADD_SEALS,fcntl.F_SEAL_GROW)
        with self.assertRaises(ValueError): handoff._read(no_seals,"4"*64,owner=os.getuid())
        with tempfile.TemporaryFile() as ordinary:
            ordinary.write(self.packet)
            ordinary.flush()
            with self.assertRaises(ValueError): handoff._read(ordinary.fileno(),"4"*64,owner=os.getuid())

    @unittest.skipIf(os.geteuid()==0,"test explicitly simulates non-root launcher")
    def test_unprivileged_public_path_rejects_issuer_and_foreign_peer(self):
        with self.assertRaises(ValueError):
            handoff.root_activation_bytes(Path("/not-used"),self.pins,expected_request="4"*64)
        left,right=claim.channel_pair()
        with left,right:
            with self.assertRaises(ValueError):
                handoff.receive_reviewed_activation(left,1000,expected_request="4"*64)
