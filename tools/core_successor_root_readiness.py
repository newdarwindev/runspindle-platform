"""Minimal stand-alone root readiness inspection for the separately staged Core E4.

It never opens an output for writing, consumes a claim, invokes a launch, or
reads E4 approval/escrow/activation data.
"""
import fcntl
import grp
from hashlib import sha256
import json
import os
import pwd
from pathlib import Path
import re
import stat
import struct
import sys
import time
from types import SimpleNamespace


CODE_ROOT = Path("/opt/runspindle-fleet/core-successor-epoch4-code")
NO_ACL = {"system.posix_acl_access", "system.posix_acl_default"}
NATIVE_READ_COMMANDS = {"sudo":"/usr/bin/sudo","findmnt":"/usr/bin/findmnt",
                        "dmsetup":"/usr/sbin/dmsetup","lvs":"/usr/sbin/lvs"}
INSPECTION_ENV = {"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"}


class NotReady(ValueError):
    pass


def need(ok, message):
    if not ok:
        raise NotReady(message)


def hex_digest(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}",value) is not None


def digest(raw):
    return sha256(raw).hexdigest()


def canonical(data):
    return (json.dumps(data,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()


def filesystem_immutable(fd):
    return bool(struct.unpack("I",fcntl.ioctl(fd,0x80086601,struct.pack("I",0)))[0]&0x10)


def check_node(fd, *, directory, owner, mode, immutable=True):
    s=os.fstat(fd)
    need((stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode))
         and s.st_uid==owner and stat.S_IMODE(s.st_mode)==mode
         and not NO_ACL.intersection(os.listxattr(fd)) and (directory or s.st_nlink==1)
         and (not immutable or filesystem_immutable(fd)),"untrusted closure node")
    return s


def read_leaf(parent_fd, name, *, owner, mode=0o444, immutable=True, limit=24*1024*1024,
              allow_empty=False,device=None):
    fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,dir_fd=parent_fd)
    with os.fdopen(fd,"rb") as stream:
        before=check_node(fd,directory=False,owner=owner,mode=mode,immutable=immutable)
        need((0<before.st_size<=limit or allow_empty and before.st_size==0)
             and (device is None or before.st_dev==device),"invalid pinned leaf size or device")
        raw=stream.read(before.st_size+1)
        after=os.fstat(fd)
        fields=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
        need(len(raw)==before.st_size and fields(before)==fields(after)
             ==fields(os.stat(name,dir_fd=parent_fd,follow_symlinks=False)),"pinned leaf changed during read")
        return raw


def manifest(raw, expected, names=None):
    need(hex_digest(expected) and digest(raw)==expected,"detached manifest digest differs")
    data=json.loads(raw)
    need(type(data) is dict and set(data)=={"schema_version","files"}
         and type(data["schema_version"]) is int and data["schema_version"]==1
         and canonical(data)==raw and type(data["files"]) is dict and 1<=len(data["files"])<=512,
         "malformed pinned source manifest")
    files=data["files"]
    need(all(type(path) is str and re.fullmatch(
        r"[A-Za-z0-9_][A-Za-z0-9_.-]*(/[A-Za-z0-9_][A-Za-z0-9_.-]*)*",path)
        and "__pycache__" not in path.split("/") and not path.endswith((".pyc",".pyo"))
        and hex_digest(pin) for path,pin in files.items()),"unsafe pinned source filename or digest")
    need(names is None or set(files)==names,"wrong closed controller inventory")
    return files


def check_tree(fd, files, *, owner=0, immutable=True):
    root=check_node(fd,directory=True,owner=owner,mode=0o555,immutable=immutable)
    expected_dirs={"/".join(p.split("/")[:i]) for p in files for i in range(1,len(p.split("/")))}
    checked=set()
    def walk(current,prefix):
        for leaf in os.listdir(current):
            name=prefix+leaf
            if name in expected_dirs:
                sub=os.open(leaf,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=current)
                try:
                    info=check_node(sub,directory=True,owner=owner,mode=0o555,immutable=immutable)
                    need(info.st_dev==root.st_dev,"mounted or substituted closure directory")
                    walk(sub,name+"/")
                finally:
                    os.close(sub)
                continue
            need(name in files and name not in checked,"unreviewed source or bytecode")
            raw=read_leaf(current,leaf,owner=owner,immutable=immutable,device=root.st_dev,
                allow_empty=name=="tools/strix_ordinary/__init__.py" and files[name]==digest(b""))
            need(digest(raw)==files[name],"staged closure leaf differs")
            checked.add(name)
    walk(fd,"")
    need(checked==set(files),"incomplete sealed closure")


def readiness_config(raw, pin):
    need(hex_digest(pin) and digest(raw)==pin,"detached readiness config pin differs")
    c=json.loads(raw)
    need(type(c) is dict and set(c)=={"version","worker_manifest","controller_manifest",
         "interpreter","gh","archive_checker","old_markers","image_sha256","worker_uid",
         "worker_gid","worker_groups","native_commands"} and type(c["version"]) is int and c["version"]==1
         and canonical(c)==raw and all(hex_digest(c[k]) for k in ("worker_manifest",
             "controller_manifest","interpreter","gh","archive_checker","image_sha256"))
         and all(type(c[k]) is int and c[k]>0 for k in ("worker_uid","worker_gid"))
         and type(c["worker_groups"]) is list and len(c["worker_groups"])==1
         and all(type(x) is int and x>0 for x in c["worker_groups"])
         and type(c["native_commands"]) is dict and c["native_commands"].keys()==NATIVE_READ_COMMANDS.keys()
         and all(hex_digest(x) for x in c["native_commands"].values())
         and type(c["old_markers"]) is list and len(c["old_markers"])==3
         and all(hex_digest(x) for x in c["old_markers"]) and len(set(c["old_markers"]))==3,
         "wrong evidence-only readiness config")
    return c


def check_executable(path,pin):
    need(path.is_absolute() and path.resolve(strict=True)==path and hex_digest(pin),
         "unreviewed native executable")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    with os.fdopen(fd,"rb") as f:
        s=os.fstat(fd)
        need(stat.S_ISREG(s.st_mode) and s.st_uid==0 and not(s.st_mode&0o022)
             and "system.posix_acl_access" not in os.listxattr(fd)
             and sha256(f.read()).hexdigest()==pin,"native executable identity changed")


def require_reviewed_environment(env):
    need(dict(env)==INSPECTION_ENV,"unexpected root readiness environment")


def require_existing_identity(config):
    account=pwd.getpwnam("standard")
    fleet=grp.getgrnam("runspindle-fleet").gr_gid
    need((config["worker_uid"],config["worker_gid"],config["worker_groups"])
         ==(account.pw_uid,account.pw_gid,[fleet]),"reduced fleet identity drift")


def native_review(c):
    import root_observers as observer
    from tools import core_successor_runtime_bootstrap as boot, strix_core_one_job as provenance
    from tools import strix_manager_claim as claim
    from tools.runner_fleet.github_jobs import inventory,observe_push

    require_existing_identity(c)
    check_executable(Path("/usr/bin/gh"),c["gh"])
    for name,path in NATIVE_READ_COMMANDS.items():
        check_executable(Path(path).resolve(strict=True),c["native_commands"][name])
    worker=CODE_ROOT/"worker"
    runtime=boot._config((worker/"worker-runtime.json").read_bytes())
    aliases=boot._bind_legacy(runtime)
    helpers={name:module for name,module,_ in aliases}
    maintenance=helpers["image_maintenance"].ImageMaintenance.production()
    from runner_fleet import stage_image
    from tools.runner_fleet.storage_identity import storage_identity
    custody=helpers["ordinary_generation"]
    routes=boot.worker.load_routes(worker/"fleet/direct-routes.json")
    scope=boot.entry.scope
    need(len(routes)==1 and scope.scoped_route(routes[0]) and routes[0].workflow_blob==scope.WORKFLOW_BLOB,
         "installed singleton route changed")
    for role in ("custody","manager"):
        actual=claim.manager_identity(Path(runtime[role+"_path"]))
        need(actual==runtime[role+"_identity"],"installed operational lock identity differs")
    need(Path(runtime["custody_path"])==maintenance.lock_path
         and Path(runtime["manager_path"])==stage_image.LEDGER/"manager.lock",
         "observed locks are not the existing native locks")

    # These three locations are read-only evidence, never authorization for E4.
    old_path=(scope.ONE_SHOT_CLAIM,
         CODE_ROOT.parent/"core-serial-epoch2/automatic-first-consumed.json",
         CODE_ROOT.parent/"core-serial-epoch3/automatic-first-consumed.json")
    def old_spent():
        raw=tuple(provenance.read_pin(path,pin) for path,pin in zip(old_path,c["old_markers"],strict=True))
        scope.spent_scope(raw[0])
        return raw
    review=observer.review.ReviewScope(scope.REPOSITORY,scope.REPOSITORY_ID,scope.RUN,scope.ATTEMPT,
         scope.HEAD,scope.BRANCH,scope.WORKFLOW,scope.WORKFLOW_BLOB,c["image_sha256"],
         (runtime["baseline_job"],"validation / component",runtime["baseline_runner"]),
         (scope.SPENT_JOB,"validation / auth_2"),tuple(sorted(scope.JOBS.items())),
         runtime["prior_canary_runner"],tuple(c["old_markers"]),7*(1<<30),1500)
    api=observer.ReadOnlyGitHub("/usr/bin/gh",c["gh"],c["worker_uid"],c["worker_gid"],
                                tuple(c["worker_groups"]),scope.REPOSITORY)
    def github():
        route=routes[0]
        observed=observe_push(api,route,scope.RUN,statuses=("pending","queued","in_progress"),
                              actor_ids={boot.worker.OWNER})
        prefix=f"/repos/{scope.REPOSITORY}/actions/runs/{scope.RUN}"
        return api("GET",prefix),observed.workflow_blob,inventory(
                  api,prefix+f"/attempts/{scope.ATTEMPT}/jobs","jobs")
    def archives(resource):
        path=provenance.ARCHIVE_CHECKER
        need(c["archive_checker"]==provenance.ARCHIVE_CHECKER_SHA,"archive ABI pin differs")
        raw=provenance.read_pin(path,c["archive_checker"])
        private={"__name__":"_e4_read_only_native_archive","__file__":str(path)}
        exec(compile(raw,str(path),"exec"),private)  # exact pre-reviewed existing reader, not CLI
        return private["read_receipt"](resource)
    def host():
        stage_image.require_no_guest_processes()
        b=boot.worker.observe_capacity(stage_image.LEDGER,storage_identity)
        return {"root_free":b["root_free"],"fleet_free":b["filesystem_free"],
             "thin_pool_free":b["pool_free"],"memory_available":b["available_memory"],
             "metadata_bp":int(100*b["pool_metadata_percent"]),"thin_mode":"rw"}
    def image(rows):
        media=custody.paths(maintenance.lock_path.parent,c["image_sha256"])
        with maintenance.locked(exclusive=False,participant="state"):
            custody.verify_admission(maintenance,rows,media[0],c["image_sha256"])
        return True
    # Deliberately no ReviewAnchors: no claim dir or authorization pins exist.
    readonly=observer.RootObservers(SimpleNamespace(expected=review),github,
           stage_image.ReadOnlyStagingLedger(stage_image.LEDGER).all_resources,
           archives,old_spent,host,image,lambda *_:False,lambda:int(time.time()))
    row,_,capacity,seen=readonly._observe(False)
    bounds={"root_free":30*(1<<30),"fleet_free":46*(1<<30)+3*(1<<28),
            "thin_pool_free":46*(1<<30)+3*(1<<28),"memory_available":13*(1<<30)}
    need(all(type(capacity[k]) is int and capacity[k]>=floor for k,floor in bounds.items())
         and capacity["thin_mode"]=="rw" and 0<=capacity["metadata_bp"]<8000,"native capacity below qualification floor")
    return {"ready_for_review":True,"execution_authority":False,"current_job":row["name"],
            "read_at_unix":seen,"current_attempt_first_quality_unassigned":True,
            "protected_queue_or_claim_mutation":False}


def main(argv):
    need(len(argv)==4 and argv[1] in ("inspect-closures","inspect-readiness")
         and hex_digest(argv[2]) and hex_digest(argv[3])
         and os.geteuid()==0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
         "only root isolated read-only inspection is supported")
    require_reviewed_environment(os.environ)
    need(CODE_ROOT.resolve(strict=True)==CODE_ROOT
         and Path(__file__).resolve(strict=True)==CODE_ROOT/"startup/root_readiness.py",
         "incorrect protected startup root")
    p=os.open(CODE_ROOT,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    opened=[]
    try:
        check_node(p,directory=True,owner=0,mode=0o755,immutable=False)
        startup=os.open("startup",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=p)
        opened.append(startup)
        check_node(startup,directory=True,owner=0,mode=0o555)
        need(digest(read_leaf(startup,"root_readiness.py",owner=0,limit=65536))==argv[3],
             "detached startup source pin differs")
        c=readiness_config(read_leaf(startup,"readiness.json",owner=0,mode=0o400,limit=65536),argv[2])
        check_executable(Path(sys.executable).resolve(strict=True),c["interpreter"])
        expected_controller={"root_observers.py","tools/core_post_canary_review.py"}
        for name in ("worker","controller"):
            sub=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=p)
            opened.append(sub)
            files=manifest(read_leaf(p,name+"-manifest.json",owner=0,limit=65536),
                           c[name+"_manifest"],expected_controller if name=="controller" else None)
            need((name!="worker" or len(files)==97)
                 and Path(os.readlink(f"/proc/self/fd/{sub}"))==CODE_ROOT/name,"unexpected staged code root")
            check_tree(sub,files)
    finally:
        for fd in reversed(opened):
            os.close(fd)
        os.close(p)
    if argv[1]=="inspect-closures":
        return {"verified_worker_files":97,"verified_controller_files":2,"execution_authority":False}
    sys.path[:0]=[str(CODE_ROOT/"worker"),str(CODE_ROOT/"controller")]
    return native_review(c)


if __name__=="__main__":
    try:
        print(canonical(main(sys.argv)).decode().strip())
    except Exception as error:
        detail=str(error) if type(error) is NotReady else type(error).__name__
        print("E4 readiness refused ("+detail+")",file=sys.stderr)
        raise SystemExit(2) from None
