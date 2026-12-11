"""Authed one-shot Core issue flow; no selector, activation, registration or launch."""
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import time
from types import ModuleType

CODE=Path("/opt/runspindle-fleet/core-successor-epoch4-code")
FLOW=CODE/"issue-flow"
PRIVATE=CODE.parent/"core-successor-epoch4"
VERIFIED_OWNER_RECEIPT=CODE.parent/"core-successor-epoch4-owner-issue.json"
ENV={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"}
NO_ACL={"system.posix_acl_access","system.posix_acl_default"}
IMMUTABLE=0x10


class IssueFlowRefused(ValueError):
    pass


def need(value,why):
    if not value:raise IssueFlowRefused(why)


def pin(x):
    return type(x) is str and re.fullmatch(r"[a-f0-9]{64}",x) is not None


def sha(b):
    return sha256(b).hexdigest()


def raw(x):
    return (json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()


def parse(b, fields):
    v=json.loads(b)
    need(type(v) is dict and set(v)==set(fields.split()) and raw(v)==b,"unexpected canonical detached input")
    return v


def flags(fd):
    return struct.unpack("I",fcntl.ioctl(fd,0x80086601,struct.pack("I",0)))[0]


def noacl(fd):
    return not NO_ACL.intersection(os.listxattr(fd))


def read_exact_leaf(path, expected, mode, limit=65536):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        n=os.fstat(fd)
        need(path.resolve(strict=True)==path and n.st_uid==0 and stat.S_ISREG(n.st_mode)
             and n.st_nlink==1 and stat.S_IMODE(n.st_mode)==mode and noacl(fd)
             and flags(fd)&IMMUTABLE and 0<n.st_size<=limit,"unreviewed immutable root input")
        data=f.read(limit+1)
        need(len(data)==n.st_size and sha(data)==expected,"detached evidence digest differs")
        return data


def module_from(name,path,source):
    need(name not in sys.modules,"pre-bound candidate module")
    module=ModuleType(name);module.__file__=str(path);sys.modules[name]=module
    try:exec(compile(source,str(path),"exec"),module.__dict__)
    except BaseException:del sys.modules[name];raise
    return module


def seal(fd):
    before=os.fstat(fd)
    current=flags(fd)
    if not current&IMMUTABLE:
        fcntl.ioctl(fd,0x40086602,struct.pack("I",current|IMMUTABLE))
    after=os.fstat(fd)
    need(flags(fd)&IMMUTABLE and (before.st_dev,before.st_ino,before.st_size)==
         (after.st_dev,after.st_ino,after.st_size),"immutable inode readback failed; preserve")
    os.fsync(fd)


def new_leaf(parent,name,data,*,mode=0o400,immutable=True):
    # Only ever called inside the fresh private namespace anchored by this invocation.
    need(Path(name).name==name and type(data) is bytes and 0<=len(data)<=512*1024,"invalid new exact private leaf")
    fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,mode,dir_fd=parent)
    try:
        os.fchown(fd,0,0);os.fchmod(fd,mode)
        with os.fdopen(os.dup(fd),"wb") as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        node=os.fstat(fd)
        need(node.st_uid==0 and node.st_nlink==1 and noacl(fd),"new private leaf unexpectedly changed")
        if immutable:seal(fd)
        os.fsync(parent)
        return node.st_ino
    finally:os.close(fd)


def protected_context(argv):
    need(os.geteuid()==0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
         and dict(os.environ)==ENV and Path(__file__).resolve(strict=True)==FLOW/"issue_flow.py"
         and len(argv)==5 and all(pin(v) for v in argv[1:]),"only independently authorized root issue-flow mode")
    context_sha,code_sha,receipt_sha,event_sha=argv[1:]
    read_exact_leaf(FLOW/"issue_flow.py",code_sha,0o444)
    c=parse(read_exact_leaf(FLOW/"context.json",context_sha,0o400),
            "version issue_operator_source issue_preview_context bridge_source stable_policy_sha256 job_id")
    need(type(c["version"]) is int and c["version"]==1
         and type(c["job_id"]) is int and c["job_id"]>0
         and all(pin(c[k]) for k in ("issue_operator_source","issue_preview_context","bridge_source","stable_policy_sha256")),
         "invalid detached issue-flow context")
    f=os.open(FLOW,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        s=os.fstat(f)
        need(s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o555 and flags(f)&IMMUTABLE and noacl(f)
             and set(os.listdir(f))=={"issue_flow.py","context.json","stable_binding.py"},"unreviewed issue-flow code closure")
    finally:os.close(f)
    receipt=read_exact_leaf(VERIFIED_OWNER_RECEIPT,receipt_sha,0o400)
    return c,receipt,receipt_sha,event_sha


def build(c,receipt,receipt_sha,event_sha):
    import importlib
    site=CODE/"issue/issue_once.py"
    op=module_from("_stable_scope_protected_issue_operator",site,read_exact_leaf(site,c["issue_operator_source"],0o444))
    config,files=op.bootstrap(c["issue_preview_context"],c["issue_operator_source"])
    # The bridge imports the already verified exact issue-operator bytes only.
    need("tools.core_successor_issue_operator" not in sys.modules,"issue operator namespace pre-bound")
    sys.modules["tools.core_successor_issue_operator"]=op
    bridge_path=FLOW/"stable_binding.py"
    bridge=module_from("_verified_stable_e4_issue_bridge",bridge_path,
                       read_exact_leaf(bridge_path,c["bridge_source"],0o444))
    pins=bridge.VerifiedExternalReceiptPins(receipt_sha,event_sha,c["stable_policy_sha256"],
                                             c["issue_preview_context"],c["job_id"])
    # Fresh observation starts after the external owner decision, while the
    # operator is here, never while a person is trying to answer.
    native=op.live_preview(c["issue_preview_context"],config,files)
    wire=bridge.bind_fresh_issue_wire(pins,receipt,native,int(time.time()))
    need(wire["issue_executed"] is False and wire["execution_authority"] is False,
         "fresh preview returned execution authority")
    roles={alias:(CODE/"worker"/leaf).read_bytes() for alias,leaf in op.ROLE_MAP.items()}
    need(all(sha(roles[k])==native["policy"]["source_sha256"][k] for k in roles),"role source bytes drift")
    issuer=importlib.import_module("tools.core_successor_issuer")
    return op,issuer,roles,wire,native


def refuse_existing_authority():
    for path in (PRIVATE,Path("/var/lib/runspindle-fleet/images/dispatcher-transition-epoch4")):
        try:path.lstat()
        except FileNotFoundError:continue
        raise IssueFlowRefused("authority root or live selector already exists; preserve and stop")


def issue_once(c,receipt,op,issuer,roles,wire,native,*,clock=time.time,invoke=subprocess.run):
    # Enter only after the protected main authenticated the receipt and wired
    # the exact staged modules. No import or test calls this production body.
    need(os.geteuid()==0 and dict(os.environ)==ENV and
         Path(__file__).resolve(strict=True)==FLOW/"issue_flow.py","fixed protected issuer flow only")
    refuse_existing_authority()
    op.require_fresh(native["preflight"],int(clock()))
    need(int(clock())<=wire["must_expire_at_unix"],"owner decision or live preview expired before preparation")
    os.umask(0o077)
    anchor=os.open(CODE.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    children=[]
    try:
        parent=os.fstat(anchor)
        need(parent.st_uid==0 and not parent.st_mode&0o022 and noacl(anchor),"untrusted authority namespace parent")
        os.mkdir(PRIVATE.name,mode=0o700,dir_fd=anchor) # no replace under any circumstance
        os.fsync(anchor)
        n=os.open(PRIVATE.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=anchor)
        children.append(n)
        st=os.fstat(n)
        need(st.st_uid==0 and st.st_dev==parent.st_dev and stat.S_IMODE(st.st_mode)==0o700
             and noacl(n) and Path(os.readlink(f"/proc/self/fd/{n}"))==PRIVATE,"fresh private pathname/inode mismatch")
        def child(name):
            os.mkdir(name,mode=0o700,dir_fd=n)
            d=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=n)
            children.append(d)
            return d
        a,s,e=child("approvals"),child("source"),child("escrow")
        lock_inode=new_leaf(n,"publisher.lock",b"",mode=0o600,immutable=False)
        for alias,data in sorted(roles.items()):new_leaf(s,alias,data)
        os.fchmod(s,0o500);os.fsync(s)
        policy,preflight,approval=(wire[k] for k in ("policy_bytes","preflight_bytes","issuer_wire_bytes"))
        plan={"kind":"external-exact-issue-only-invocation","generation":4,"job_id":c["job_id"],
              "context_sha256":c["issue_preview_context"],"device":st.st_dev,"inode":st.st_ino,
              "lock_inode":lock_inode,"policy_sha256":sha(policy),"preflight_sha256":sha(preflight),
              "approval_sha256":sha(approval)}
        plan_bytes=raw(plan)
        pins=issuer.ExternalIssuePins(st.st_dev,st.st_ino,lock_inode,4,c["job_id"],
                                     sha(approval),sha(policy),sha(preflight))
        expected=raw(issuer._review(pins,policy,approval,preflight,roles))
        for name,data in (("stable-owner-receipt.json",receipt),("policy.json",policy),("preflight.json",preflight),
                          ("issue-approval.json",approval),("issue-invocation.json",plan_bytes)):
            new_leaf(a,name,data)
        os.fchmod(a,0o500);os.fsync(a);os.fsync(n)
        op.require_fresh(native["preflight"],int(clock()))
        need(int(clock())<=wire["must_expire_at_unix"],"sealed preview expired; preserve new site, do not retry")
        completed=invoke(["/usr/bin/python3","-I","-S","-B",str(CODE/"issue/issue_once.py"),"issue",
                         c["issue_preview_context"],c["issue_operator_source"],sha(plan_bytes)],
                         env=ENV,cwd="/",timeout=100,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True)
        result=json.loads(completed.stdout)
        need(result.get("issue_executed") is True and result.get("execution_authority") is False
             and result.get("launch_executed") is False and result.get("job_id")==c["job_id"]
             and result.get("escrow_sha256")==sha(expected),"issuer output uncertain; preserve and reconcile")
        path=f"issued-{c['job_id']}.json"
        actual=issuer._read_file(e,path,uid=0,device=st.st_dev,immutable=False)
        need(actual==expected,"issuer escrow differs; preserve and reconcile")
        leaf=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=e)
        try:
            old=os.fstat(leaf)
            need(old.st_uid==0 and old.st_dev==st.st_dev and old.st_nlink==1 and noacl(leaf)
                 and stat.S_IMODE(old.st_mode)==0o400 and stat.S_ISREG(old.st_mode)
                 and old.st_size==len(expected) and os.pread(leaf,len(expected)+1,0)==expected,
                 "escrow leaf changed before immutable seal")
            seal(leaf)
        finally:os.close(leaf)
        os.fsync(e)
        need(issuer._read_file(e,path,uid=0,device=st.st_dev,immutable=True)==expected,
             "immutable escrow readback uncertain; do not retry")
        return {"kind":"one-issued-sealed-escrow-no-launch","issue_executed":True,"job_id":c["job_id"],
                "immutable_readback_verified":True,"escrow_sha256":sha(expected),
                "execution_authority":False,"selector_published":False,"launch_executed":False}
    finally:
        for fd in reversed(children):os.close(fd)
        os.close(anchor)


def main(argv):
    c,receipt,receipt_sha,event_sha=protected_context(argv)
    refuse_existing_authority()
    op,issuer,roles,wire,native=build(c,receipt,receipt_sha,event_sha)
    return issue_once(c,receipt,op,issuer,roles,wire,native)


if __name__=="__main__":
    try:print(raw(main(sys.argv)).decode().strip())
    except Exception as error:
        detail=str(error) if type(error) is IssueFlowRefused else type(error).__name__
        print("E4 issue flow stopped: "+detail+"; if a private site exists, preserve and reconcile.",file=sys.stderr)
        raise SystemExit(2) from None
