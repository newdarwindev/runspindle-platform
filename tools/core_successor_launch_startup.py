"""Standalone protected one-quality E4 launch. Never issues or publishes custody."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import time
from types import ModuleType

CODE=Path("/opt/runspindle-fleet/core-successor-epoch4-code")
PRIVATE=CODE.parent/"core-successor-epoch4"
FIXED_ENV={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"}


class LaunchStartupRefused(ValueError):
    pass


def need(ok,why):
    if not ok: raise LaunchStartupRefused(why)


def ispin(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}",value) is not None


def sha(raw):
    return sha256(raw).hexdigest()


def canonical(value):
    return (json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()


def parse(raw,fields):
    x=json.loads(raw)
    need(type(x) is dict and set(x)==set(fields.split()) and canonical(x)==raw,
         "invalid canonical root launch input")
    return x


def closure_context(raw,pin):
    need(ispin(pin) and sha(raw)==pin,"independent launch startup context mismatch")
    c=parse(raw,"version startup_source issue_operator_source issue_preview_context")
    need(type(c["version"]) is int and c["version"]==1
         and all(ispin(c[k]) for k in ("startup_source","issue_operator_source","issue_preview_context")),
         "only exact independent source closure context")
    return c


def invocation(raw,digest,context):
    need(ispin(digest) and sha(raw)==digest,"distinct detached launch invocation missing")
    row=parse(raw,"kind generation startup_context_sha256 job_id namespace_identity worker_identity controller_identity "
                  "approval_sha256 escrow_sha256 activation_sha256 new_selector_sha256 old_selector_sha256 "
                  "record_sha256 writer_sha256 old_receipt_sha256 rollback_sha256 inspector_sha256")
    need(row["kind"]=="external-exact-core-e4-first-quality-launch-invocation"
          and type(row["generation"]) is int and row["generation"]==4
          and type(row["job_id"]) is int and row["job_id"]>0
          and row["startup_context_sha256"]==context
          and all(type(row[k]) is list and len(row[k])==2
                  and all(type(v) is int and v>0 for v in row[k]) for k in (
                   "namespace_identity","worker_identity","controller_identity"))
          and all(ispin(v) for k,v in row.items() if k.endswith("_sha256"))
          and row["new_selector_sha256"]!=row["old_selector_sha256"],
         "external approval is not an exact new E4 first-quality launch")
    return row


def protected_root(argv):
    need(os.geteuid()==0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
          and dict(os.environ)==FIXED_ENV and
          Path(__file__).resolve(strict=True)==CODE/"launch-startup/launch_once.py",
          "installed isolated root launch startup required")
    need((len(argv),argv[1:2]) in ((4,["inspect-closures"]),(5,["launch-quality"]))
          and all(ispin(x) for x in argv[2:]),"only read-only inspection or separately pinned launch-quality")


def initial(path,expected,mode):
    import fcntl,stat,struct
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    with os.fdopen(fd,"rb") as stream:
        s=os.fstat(fd)
        flags=struct.unpack("I",fcntl.ioctl(fd,0x80086601,struct.pack("I",0)))[0]
        need(path.resolve(strict=True)==path and path.parent.resolve(strict=True)==path.parent
             and s.st_uid==0 and s.st_nlink==1 and stat.S_ISREG(s.st_mode) and stat.S_IMODE(s.st_mode)==mode
             and flags&0x10 and "system.posix_acl_access" not in os.listxattr(fd)
             and 0<s.st_size<=65536,"unreviewed protected outer bootstrap leaf")
        raw=stream.read(65537)
        need(len(raw)==s.st_size and sha(raw)==expected,"detached outer source pin changed")
        return raw


def load(name,path,raw):
    need(name not in sys.modules,"stale protected module cache")
    module=ModuleType(name);module.__file__=str(path);sys.modules[name]=module
    try:exec(compile(raw,str(path),"exec"),module.__dict__)
    except BaseException: del sys.modules[name];raise
    return module


def bootstrap(context_sha,source_sha):
    location=CODE/"launch-startup"
    initial(location/"launch_once.py",source_sha,0o444)
    context=closure_context(initial(location/"context.json",context_sha,0o400),context_sha)
    path=CODE/"startup/root_readiness.py"
    ready=load("_launch_root_readiness_checks",path,initial(path,context["startup_source"],0o444))
    fd=os.open(location,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        ready.check_node(fd,directory=True,owner=0,mode=0o555)
        need(set(os.listdir(fd))=={"launch_once.py","context.json"},"unreviewed launch startup import")
    finally:os.close(fd)
    issue_path=CODE/"issue/issue_once.py"
    issue=load("_reviewed_e4_issue_bootstrap_for_launch",issue_path,
               initial(issue_path,context["issue_operator_source"],0o444))
    # Only source closure verification; never call issue/preview/main.
    cfg,files=issue.bootstrap(context["issue_preview_context"],context["issue_operator_source"])
    need(cfg["startup_source"]==context["startup_source"],"readiness source cross-pin differs")
    return cfg,files,ready


def launch_exact(cfg,files,ready,context_sha,invocation_sha):
    from tools import core_successor_issuer as escrow, core_successor_launcher as launch
    from tools import core_successor_provider_binding as provider, core_successor_runtime_bootstrap as boot
    from tools import strix_core_one_job as provenance, strix_core_serial_route as scope, strix_manager_claim as claim
    from tools.runner_fleet.github_jobs import Route
    import root_observers

    # This source only reads a pre-existing, independently reviewed root namespace.
    f=os.open(PRIVATE,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    children=[]
    try:
        w=os.open(CODE/"worker",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        children.append(w)
        ns=os.fstat(f)
        need(Path(os.readlink(f"/proc/self/fd/{f}"))==PRIVATE,"different protected authority namespace")
        escrow._check_dir(f,uid=0,mode=0o700,device=ns.st_dev)
        opts={"uid":0,"device":ns.st_dev}
        a=escrow._open_dir(f,"approvals",mode=0o500,**opts);children.append(a)
        claims=escrow._open_dir(f,"claims",mode=0o700,**opts);children.append(claims)
        p=invocation(escrow._read_file(a,"launch-invocation.json",immutable=True,**opts),
                     invocation_sha,context_sha)
        fs=os.fstat(w); ct=(CODE/"controller").stat()
        need(p["namespace_identity"]==[ns.st_dev,ns.st_ino] and
             p["worker_identity"]==[fs.st_dev,fs.st_ino] and p["controller_identity"]==[ct.st_dev,ct.st_ino],
             "independently reviewed real package and authority inode pins differ")
        launch.verify_closed_tree(w,files,identity=tuple(p["worker_identity"]))
        rd=ready.readiness_config(provenance.read_pin(CODE/"startup/readiness.json",cfg["startup_config"],
                                  immutable=True),cfg["startup_config"])
        ready.require_existing_identity(rd)
        for name,path in ready.NATIVE_READ_COMMANDS.items():
            ready.check_executable(Path(path).resolve(strict=True),rd["native_commands"][name])
        need(rd["old_markers"][2]==cfg["old_marker"],"readiness and controller historical marker pins differ")
        runtime=boot._config((CODE/"worker/worker-runtime.json").read_bytes())
        modules=dict((name,module) for name,module,_ in boot._bind_legacy(runtime))
        maintenance=modules["image_maintenance"].ImageMaintenance.production()
        from runner_fleet import stage_image
        from tools.runner_fleet.storage_identity import storage_identity
        locks={n:gate.manager_identity(runtime[n+"_path"]) for n in ("custody","manager")}
        need(all(locks[n]==runtime[n+"_identity"] for n in locks)
             and maintenance.lock_path==Path(runtime["custody_path"])
             and stage_image.LEDGER/"manager.lock"==Path(runtime["manager_path"]),"operational lock identity drift")
        cohort=tuple(sorted(scope.JOBS.items()))
        need(p["job_id"]==cohort[1][0] and cohort[1][1]=="validation / quality","unrelated job cannot launch")
        expected=root_observers.review.ReviewScope(scope.REPOSITORY,scope.REPOSITORY_ID,scope.RUN,
                scope.ATTEMPT,scope.HEAD,scope.BRANCH,scope.WORKFLOW,scope.WORKFLOW_BLOB,rd["image_sha256"],
                (runtime["baseline_job"],"validation / component",runtime["baseline_runner"]),
                (scope.SPENT_JOB,"validation / auth_2"),cohort,runtime["prior_canary_runner"],
                tuple(rd["old_markers"]),7*(1<<30),1500)
        cl=os.fstat(claims)
        anchors=root_observers.ReviewAnchors(expected,claims,(cl.st_dev,cl.st_ino),0,p["approval_sha256"],
              p["escrow_sha256"],cfg["worker_manifest"],cfg["interpreter"],cfg["old_marker"])
        launch_pins=launch.DetachedLaunchPins(tuple(p["namespace_identity"]),tuple(p["worker_identity"]),
              p["approval_sha256"],p["escrow_sha256"],cfg["worker_manifest"],cfg["interpreter"],cfg["old_marker"],
              p["job_id"],rd["worker_uid"],rd["worker_gid"],tuple(rd["worker_groups"]),
              Path(runtime["custody_path"]),tuple(locks["custody"]),Path(runtime["manager_path"]),tuple(locks["manager"]))
        activation=provider.DetachedProviderPins(p["activation_sha256"],"core-successor-epoch4",
              p["old_selector_sha256"],p["new_selector_sha256"],p["approval_sha256"],anchors.request_sha256(),
              files["tools/strix_pilot.py"],files["tools/core_custody_epoch4/state.py"],p["job_id"])

        api=root_observers.ReadOnlyGitHub("/usr/bin/gh",rd["gh"],rd["worker_uid"],rd["worker_gid"],
                                         tuple(rd["worker_groups"]),scope.REPOSITORY)
        archive=provenance.ARCHIVE_CHECKER
        need(rd["archive_checker"]==provenance.ARCHIVE_CHECKER_SHA,"sealed archive checker pin differs")
        archive_module=load("_launch_e4_native_archive_reader",archive,provenance.read_pin(archive,rd["archive_checker"]))
        old=(scope.ONE_SHOT_CLAIM,CODE.parent/"core-serial-epoch2/automatic-first-consumed.json",
             CODE.parent/"core-serial-epoch3/automatic-first-consumed.json")
        def spent():
            raws=tuple(provenance.read_pin(path,pin) for path,pin in zip(old,rd["old_markers"],strict=True))
            scope.spent_scope(raws[0])
            return raws
        observers=root_observers.bind_native(anchors,api,boot.worker,stage_image,modules["ordinary_generation"],
               archive_module.read_receipt,maintenance,storage_identity,spent,
               Route(scope.REPOSITORY,scope.REPOSITORY_ID,scope.WORKFLOW,scope.WORKFLOW_BLOB))
        launch_source=CODE/"launch/one_quality_bundle.py"
        bundle=load("_exact_e4_sealed_composition",launch_source,
                    initial(launch_source,cfg["launch_bundle_source"],0o444))
        bundle_pins=bundle.OutsideLaunch(launch_pins,activation,p["record_sha256"],p["writer_sha256"],
               p["old_selector_sha256"],p["old_receipt_sha256"],p["rollback_sha256"],p["inspector_sha256"],scope.WORKFLOW)
        readback=bundle.NativeBundleReadback(bundle_pins,f,rd["image_sha256"],modules["ordinary_generation"],maintenance)
        # The existing worker handshake/claim and independent terminal checks remain unchanged.
        return bundle.invoke_once(f,w,bundle_pins,readback,observers,clock=lambda:int(time.time()))
    finally:
        for fd in reversed(children):os.close(fd)
        os.close(f)


def main(argv):
    protected_root(argv)
    c,files,ready=bootstrap(argv[2],argv[3])
    if argv[1]=="inspect-closures":
        return {"verified_worker_files":len(files),"verified_controller_files":2,"verified_launch_files":1,
                "execution_authority":False,"opened_private_authority":False}
    return launch_exact(c,files,ready,argv[2],argv[4])


if __name__=="__main__":
    try: print(canonical(main(sys.argv)).decode().strip())
    except Exception as error:
        detail=str(error) if type(error) is LaunchStartupRefused else type(error).__name__
        print("E4 launch startup refused ("+detail+")",file=sys.stderr)
        raise SystemExit(2) from None
