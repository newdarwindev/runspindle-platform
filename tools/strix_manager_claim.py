"""Before-claim handoff for existing serial fleet manager lock.

This does not acquire or replace the fleet lock. The same reduced worker
sends an authenticated request from inside its genuine State.lock(), retains
that lock through execution, and may not proceed until the supervisor has
verified the kernel holder and committed its no-replace attempt marker.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct


class Refused(ValueError):
    pass


def need(x, m):
    if not x:
        raise Refused(m)


def pin(x):
    return type(x) is str and re.fullmatch(r"[0-9a-f]{64}", x) is not None


def raw(v):
    return (json.dumps(v, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def manager_identity(path):
    path = Path(path)
    need(path.is_absolute() and path.resolve(strict=True) == path, "manager lock alias")
    s = path.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1, "wrong manager lock type")
    return [s.st_dev,s.st_ino,s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode)]


def kernel_has_lock(pid, storage, lines):
    """Observe the kernel, not a worker-supplied claim or an idle SQLite row."""
    device, inode = storage[:2]
    for line in lines.splitlines():
        fields=line.split()
        if len(fields)!=8 or fields[1:4]!=["FLOCK","ADVISORY","WRITE"] or fields[4]!=str(pid):
            continue
        try:
            major,minor,ino=fields[5].split(":")
            if (int(major,16),int(minor,16),int(ino))==(os.major(device),os.minor(device),inode) and fields[6:]==["0","EOF"]:
                return True
        except ValueError:
            continue
    return False


def channel_pair():
    supervisor,worker=socket.socketpair(socket.AF_UNIX,socket.SOCK_SEQPACKET)
    supervisor.setsockopt(socket.SOL_SOCKET,socket.SO_PASSCRED,1)
    return supervisor,worker


def authorizes(supervisor, *, pid, uid, gid, path, expected, scope_digest, create_claim,
               proc_locks=Path("/proc/locks"), timeout=75):
    """Fail closed before writing a claim unless the actual child owns the lock."""
    need(pin(scope_digest) and type(pid) is int and pid>0,"invalid reviewed worker identity")
    supervisor.settimeout(timeout)
    wanted=struct.calcsize("3i")
    body,meta,flags,_=supervisor.recvmsg(1024,socket.CMSG_SPACE(wanted))
    need(bool(body) and not flags&(socket.MSG_TRUNC|socket.MSG_CTRUNC),"missing or truncated lock proof")
    creds=[struct.unpack("3i",value) for l,t,value in meta
           if l==socket.SOL_SOCKET and t==socket.SCM_CREDENTIALS and len(value)==wanted]
    need(creds==[(pid,uid,gid)],"lock proof from unexpected kernel peer")
    need(body==raw({"gate":"held-manager-lock","plan_sha256":scope_digest}),"unreviewed lock request")
    need(manager_identity(path)==expected and kernel_has_lock(pid,expected,proc_locks.read_text()),
         "kernel does not show the expected worker holding the exact manager lock")
    claim=create_claim()
    need(pin(claim),"claim write readback invalid; do not start")
    supervisor.sendall(raw({"gate":"root-claim-durable","plan_sha256":scope_digest,"claim_sha256":claim}))
    return claim


def check_before_admission(worker_channel, scope_digest, *, timeout=75):
    need(pin(scope_digest),"invalid immutable plan digest")
    worker_channel.settimeout(timeout)
    worker_channel.sendall(raw({"gate":"held-manager-lock","plan_sha256":scope_digest}))
    answer,_,flags,_=worker_channel.recvmsg(1024)
    need(bool(answer) and not flags&socket.MSG_TRUNC,"no authenticated root claim; do not start")
    ack=json.loads(answer)
    need(type(ack) is dict and set(ack)=={"gate","plan_sha256","claim_sha256"} and
         ack["gate"]=="root-claim-durable" and ack["plan_sha256"]==scope_digest and pin(ack["claim_sha256"]),
         "wrong root claim readback")
    return ack["claim_sha256"]
