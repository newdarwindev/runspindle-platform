"""Protected E4 selector and activation publisher. Never registers or launches a job."""
from contextlib import contextmanager
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
from types import ModuleType

CODE=Path("/opt/runspindle-fleet/core-successor-epoch4-code")
HERE=CODE/"selector-publisher"
PRIVATE=CODE.parent/"core-successor-epoch4"
ENV={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"}
PRESERVE=("image_sha256","image_identity","manifest_sha256","manifest_identity","directory_identity",
          "custody_lock","legacy_boundary")


class Refused(ValueError):
    pass


def need(ok,why):
    if not ok:raise Refused(why)


def sha(raw):
    return sha256(raw).hexdigest()


def pin(x):
    return type(x) is str and len(x)==64 and all(k in "0123456789abcdef" for k in x)


def canonical(x):
    return (json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()


def parse(raw,fields=None):
    data=json.loads(raw)
    need(type(data) is dict and canonical(data)==raw and
         (fields is None or set(data)==set(fields.split())),"wrong canonical selector input")
    return data


def bootstrap_read(path,pin_sha,mode):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(fd)
        bits=struct.unpack("I",fcntl.ioctl(fd,0x80086601,struct.pack("I",0)))[0]
        need(path.resolve(strict=True)==path and st.st_uid==0 and st.st_nlink==1 and
             stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode)==mode and bits&0x10 and
             "system.posix_acl_access" not in os.listxattr(fd) and 0<st.st_size<=65536,
             "untrusted protected selector bootstrap leaf")
        raw=f.read(65537)
        need(len(raw)==st.st_size and sha(raw)==pin_sha,"detached bootstrap pin mismatch")
        return raw


def load(name,path,data):
    need(name not in sys.modules,"protected module prebound")
    m=ModuleType(name);m.__file__=str(path);sys.modules[name]=m
    try:exec(compile(data,str(path),"exec"),m.__dict__)
    except BaseException:del sys.modules[name];raise
    return m


def bootstrap(context_sha,source_sha):
    bootstrap_read(HERE/"selector_once.py",source_sha,0o444)
    c=parse(bootstrap_read(HERE/"context.json",context_sha,0o400),"version launch_startup_source launch_startup_context")
    need(type(c["version"]) is int and c["version"]==1 and
         pin(c["launch_startup_source"]) and pin(c["launch_startup_context"]),"wrong detached selector context")
    startup=CODE/"launch-startup/launch_once.py"
    module=load("_e4_selector_launch_bootstrap_only",startup,bootstrap_read(startup,c["launch_startup_source"],0o444))
    cfg,files,ready=module.bootstrap(c["launch_startup_context"],c["launch_startup_source"])
    d=os.open(HERE,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        ready.check_node(d,directory=True,owner=0,mode=0o555)
        need(set(os.listdir(d))=={"selector_once.py","context.json"},"unreviewed selector package import")
    finally:os.close(d)
    return cfg,files,ready


def draft(bundle,sources,original_policy,old_receipt,old_selector,ledger):
    """Deterministic read-only candidate; never returns approval bytes."""
    prior=parse(old_selector)
    receipt=parse(old_receipt)
    policy=parse(original_policy)
    escrow=parse(bundle["escrow"])
    scope=bundle["scope"]
    job=bundle["job_id"]
    need(type(job) is int and job>0 and bundle["name"]=="validation / quality"
         and all(pin(sources[k]) for k in ("dispatcher","state","gate","witness"))
         and type(prior["epoch"]) is int and prior["epoch"]==3
         and prior["legacy_receipt_sha256"]==sha(old_receipt)
         and receipt["writer_policy_sha256"]==sha(original_policy)
         and receipt["image_sha256"]==scope["image_sha256"]
         and policy["source_participants"]["dispatcher"]==prior["legacy_dispatcher_sha256"],
         "wrong sealed old v1 image, policy or E3 selector")
    need(escrow.get("kind")=="private-core-successor-issued-escrow-no-launch-authority"
         and type(escrow.get("generation")) is int and escrow["generation"]==4
         and type(escrow.get("job_id")) is int and escrow["job_id"]==job
         and escrow.get("execution_authority") is False
         and canonical(escrow.get("scope"))==canonical(scope)
         and escrow.get("old_spent_sha256")==bundle["e3_spent_sha256"],
         "sealed escrow does not match exact first quality")
    guard={"max_parallel":1,"memory_limit_bytes":7*(1<<30),"runtime_max_seconds":1500}
    # Exact expected representation, never a proposed substitute for owner approval.
    bound={"kind":"external-core-successor-first-quality-launch","generation":4,"job_id":job,
       "job_name":bundle["name"],"scope":scope,"escrow_sha256":sha(bundle["escrow"]),
       "installed_manifest_sha256":bundle["worker_manifest"],"interpreter_sha256":bundle["interpreter"],
       "spent_before_sha256":bundle["e3_spent_sha256"],"guard":guard}
    approval_sha=sha(canonical(bound))
    challenge=sha(canonical({"action":"exact-first-quality-only","approval":approval_sha,
                             "escrow":bound["escrow_sha256"],"scope":bound}))
    new_policy=policy|{"source_participants":policy["source_participants"]|{
        "dispatcher":sources["dispatcher"],"state":sources["state"]}}
    writer=canonical(new_policy)
    candidate={"dispatcher_sha256":sources["dispatcher"],"verifier_sha256":sha(canonical({
         "custody_transition_gate.py":sources["gate"],"custody_transition.py":sources["witness"]})),
         "writer_policy_sha256":sha(writer)}
    record=canonical({"version":2,"scope":"strix-ordinary-serial","epoch":4,
       "predecessor":{"receipt_sha256":sha(old_receipt),"dispatcher_sha256":prior["legacy_dispatcher_sha256"],
                      "writer_policy_sha256":sha(original_policy)},
       "candidate":candidate,"preserved":{k:receipt[k] for k in PRESERVE}})
    cohort={k:scope[k] for k in ("repository","run_id","attempt","head_sha")}
    need(type(bundle["workflow_id"]) is int and bundle["workflow_id"]>0,"wrong workflow")
    cohort.update(workflow_id=bundle["workflow_id"],job_ids=[job])
    sel=canonical({"epoch":4,"record_sha256":sha(record),"legacy_receipt_sha256":sha(old_receipt),
                   "legacy_dispatcher_sha256":prior["legacy_dispatcher_sha256"],**candidate,
                   "job_cohort":cohort,"predecessor_selector_sha256":sha(old_selector),
                   "launch_approval_sha256":approval_sha})
    activation=canonical({"kind":"external-core-successor-versioned-binding","generation":4,
              "old_provenance_selector_sha256":sha(old_selector),"new_selector_sha256":sha(sel),
              "launch_approval_sha256":approval_sha,"request_sha256":challenge,
              "worker_sha256":sources["dispatcher"],"state_sha256":sources["state"],
              "first_quality_job_id":job,"ledger":ledger})
    return {"expected_approval_sha256_not_authority":approval_sha,
       "artifacts":{"writer-policy.json":writer,"sha256-"+sha(record)+".json":record,
                    "selection.json":sel,"worker-activation.json":activation}}


def prove_decision(raw,detached_sha,context,evidence_sha,native,decision):
    need(pin(detached_sha) and sha(raw)==detached_sha,"independently reviewed publication decision required")
    p=parse(raw,"kind generation context_sha256 evidence_sha256 approval_sha256 artifact_sha256")
    require={"writer-policy.json","selection.json","worker-activation.json"}
    hashes={k:sha(v) for k,v in native["artifacts"].items()}
    need(p["kind"]=="external-exact-E4-inactive-selector-and-activation-publication" and
         type(p["generation"]) is int and p["generation"]==4 and p["context_sha256"]==context
         and p["evidence_sha256"]==evidence_sha and p["artifact_sha256"]==hashes and require<=hashes.keys()
         and p["approval_sha256"]==sha(decision)==native["expected_approval_sha256_not_authority"],
         "publication declaration or genuine stable launch approval does not match exact artifacts")
    return p


def no_entry(path):
    try:path.lstat()
    except FileNotFoundError:return
    raise Refused("new artifact or active launch invocation already exists; preserve and stop")


def check_no_claim(escrow,root_fd,attrs):
    try:
        claims=escrow._open_dir(root_fd,"claims",mode=0o700,**attrs)
    except FileNotFoundError:
        return
    try:need(not os.listdir(claims),"existing E4 claim blocks selector publication; preserve it")
    finally:os.close(claims)


@contextmanager
def custody_lock(maintenance,exclusive):
    """Preserve the real native lock proof but refuse blocking acquisition."""
    need(signal.getitimer(signal.ITIMER_REAL)==(0.0,0.0),"unexpected preexisting timer")
    def refused(_signal,_frame):
        raise Refused("native custody lock acquisition timed out")
    previous=signal.signal(signal.SIGALRM,refused)
    try:
        signal.setitimer(signal.ITIMER_REAL,3.0)
        with maintenance.locked(exclusive=exclusive,participant="state"):
            signal.setitimer(signal.ITIMER_REAL,0)
            yield
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        signal.signal(signal.SIGALRM,previous)


@contextmanager
def manager_lock(path,pins):
    def inspect(s):
        return [s.st_dev,s.st_ino,s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode)]
    fd=os.open(path,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        st=os.fstat(fd)
        need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and inspect(st)==pins,
             "exact manager inode changed before locking")
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        need(inspect(path.lstat())==pins,"exact manager pathname changed")
        yield
        need(inspect(path.lstat())==pins,"exact manager pathname changed during publication")
    finally:os.close(fd)


def fsync_directory(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:os.fsync(fd)
    finally:os.close(fd)


def seal_existing_new_leaf(path, raw, *, uid,gid,mode,maintenance):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,mode)
    with os.fdopen(fd,"wb") as f:
        os.fchown(f.fileno(),uid,gid)
        os.fchmod(f.fileno(),mode);f.write(raw);f.flush();os.fsync(f.fileno())
    maintenance.seal_file(path,uid,mode)


def publish(code_env, native, proof, root_fd, maintenance,generation,image_module,readback,clock):
    """Write only exact E4 artifacts; caller holds both native locks."""
    now=int(clock())
    need(0<=now-code_env["observed_at"]<=30 and proof(),"stale or changed pre-publication evidence")
    base=maintenance.lock_path.parent
    target=base/"dispatcher-transition-epoch4"
    no_entry(target)
    no_entry(PRIVATE/"worker-activation.json")
    no_entry(PRIVATE/"approvals/launch-invocation.json")
    image_module._trusted_parent(base,maintenance.trusted_root,0,include_ancestors=True)
    scratch=Path(tempfile.mkdtemp(prefix=".e4-transition-inert-",dir=base))
    os.chown(scratch,0,maintenance.group_gid);scratch.chmod(0o750)
    data=native["artifacts"]
    for name,raw in sorted(data.items(),key=lambda x:x[0]=="selection.json"):
        if name=="worker-activation.json":continue
        seal_existing_new_leaf(scratch/name,raw,uid=0,gid=maintenance.group_gid,mode=0o440,maintenance=maintenance)
        need(generation._bundle_file(maintenance,scratch/name,read=True)[1]==raw,"candidate sealed leaf readback drift")
    fsync_directory(scratch)
    need(proof() and 0<=int(clock())-code_env["observed_at"]<=30 and readback()==native,
         "local source or current approval drift; preserve inert scratch")
    image_module._rename_noreplace(scratch,target)
    fsync_directory(base)
    for name,raw in data.items():
        if name=="worker-activation.json":continue
        need(generation._bundle_file(maintenance,target/name,read=True)[1]==raw,
             "new immutable selector readback mismatch; no activation")
    need(proof() and 0<=int(clock())-code_env["observed_at"]<=30, "local authorization or readiness changed before activation")
    actual=PRIVATE/"worker-activation.json"
    seal_existing_new_leaf(actual,data[actual.name],uid=0,gid=0,mode=0o400,maintenance=maintenance)
    os.fsync(root_fd)
    need(actual.read_bytes()==data[actual.name] and maintenance.immutable_file(actual,0,mode=0o400),
         "new activation readback failed; preserve and do not retry")
    return {"kind":"published-inactive-E4-selector-and-activation","execution_authority":False,
            "launch_executed":False,"selector_sha256":sha(data["selection.json"]),
            "activation_sha256":sha(data["worker-activation.json"])}



def protected_cli(argv):
    need(os.geteuid()==0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
          and dict(os.environ)==ENV and Path(__file__).resolve(strict=True)==HERE/"selector_once.py",
          "protected isolated root selector publisher required")
    need((len(argv),argv[1:2]) in ((5,["preview"]),(6,["publish-inactive"]))
         and all(pin(v) for v in argv[2:]),"only inert preview or independently approved inactive publication")


def operate(cfg,files,ready,context_sha,evidence_sha,publication_sha=None):
    from tools import core_successor_issuer as escrow, core_successor_launcher as launch
    from tools import core_successor_runtime_bootstrap as boot
    from tools import strix_core_one_job as provenance, strix_core_serial_route as scope, strix_manager_claim as claim
    from contextlib import nullcontext
    import time

    fd=os.open(PRIVATE,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    children=[]
    try:
        ns=os.fstat(fd)
        need(Path(os.readlink(f"/proc/self/fd/{fd}"))==PRIVATE,"wrong private root")
        escrow._check_dir(fd,uid=0,mode=0o700,device=ns.st_dev)
        attrs={"uid":0,"device":ns.st_dev}
        ap=escrow._open_dir(fd,"approvals",mode=0o500,**attrs);children.append(ap)
        es=escrow._open_dir(fd,"escrow",mode=0o700,**attrs);children.append(es)
        def read(target,name):
            return escrow._read_file(target,name,immutable=True,**attrs)
        native_source=read(ap,"selector-evidence.json")
        need(sha(native_source)==evidence_sha,"independent sealed selector evidence pin differs")
        p=parse(native_source,"version context_sha256 namespace_identity worker_identity job_id escrow_sha256 "
                    "old_selector_sha256 old_receipt_sha256 old_spent_sha256")
        order=sorted(scope.JOBS)
        job=order[1]
        need(type(p["version"]) is int and p["version"]==1 and p["context_sha256"]==context_sha
             and p["namespace_identity"]==[ns.st_dev,ns.st_ino] and type(p["job_id"]) is int and p["job_id"]==job
             and scope.JOBS[job]=="validation / quality" and p["old_spent_sha256"]==cfg["old_marker"]
             and all(pin(p[k]) for k in ("escrow_sha256","old_selector_sha256","old_receipt_sha256")),
             "wrong segregated E4 stage evidence")
        wfd=os.open(CODE/"worker",os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW);children.append(wfd)
        wst=os.fstat(wfd)
        need(p["worker_identity"]==[wst.st_dev,wst.st_ino],"staged worker physical inode pin differs")
        launch.verify_closed_tree(wfd,files,identity=tuple(p["worker_identity"]))
        start=CODE/"startup/root_readiness.py"
        obs=subprocess.run(["/usr/bin/python3","-I","-S","-B",str(start),"inspect-readiness",
              cfg["startup_config"],cfg["startup_source"]],env=ENV,cwd="/",timeout=45,
              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True)
        observed=json.loads(obs.stdout)
        need(observed.get("ready_for_review") is True and observed.get("execution_authority") is False
             and observed.get("current_attempt_first_quality_unassigned") is True
             and observed.get("current_job")=="validation / quality"
             and observed.get("protected_queue_or_claim_mutation") is False
             and type(observed.get("read_at_unix")) is int and 0<=int(time.time())-observed["read_at_unix"]<=30,
             "native read-only readiness missing/stale; no transition publication")
        rd=ready.readiness_config(provenance.read_pin(CODE/"startup/readiness.json",cfg["startup_config"],
                                  immutable=True),cfg["startup_config"])
        ready.require_existing_identity(rd)
        runtime=boot._config((CODE/"worker/worker-runtime.json").read_bytes())
        aliases=dict((name,mod) for name,mod,_ in boot._bind_legacy(runtime))
        image=aliases["image_maintenance"]
        generation=aliases["ordinary_generation"]
        from runner_fleet import stage_image
        maintenance=image.ImageMaintenance.production()
        idle=stage_image.ReadOnlyStagingLedger(stage_image.LEDGER)
        base=maintenance.lock_path.parent
        current=base/"dispatcher-transition-epoch4"
        old=base/"dispatcher-transition-epoch3"
        manager=Path(runtime["manager_path"])
        need(maintenance.lock_path==Path(runtime["custody_path"]) and manager==stage_image.LEDGER/"manager.lock"
             and all(claim.manager_identity(runtime[k+"_path"])==runtime[k+"_identity"] for k in ("manager","custody")),
             "native custody or manager lock identity changed")
        approved=publication_sha is not None
        no_entry(current)
        no_entry(PRIVATE/"worker-activation.json")
        no_entry(PRIVATE/"approvals/launch-invocation.json")
        check_no_claim(escrow,fd,attrs)
        escrow_raw=read(es,f"issued-{job}.json")
        need(sha(escrow_raw)==p["escrow_sha256"],"issued immutable escrow mismatch")
        scope_data={"repository":scope.REPOSITORY,"run_id":scope.RUN,"attempt":scope.ATTEMPT,
                    "head_sha":scope.HEAD,"workflow_blob":scope.WORKFLOW_BLOB,"image_sha256":rd["image_sha256"]}
        sources={"dispatcher":files["tools/strix_pilot.py"],"state":files["tools/core_custody_epoch4/state.py"],
                 "gate":files["tools/core_custody_epoch4/custody_transition_gate.py"],
                 "witness":files["tools/core_custody_epoch4/custody_transition.py"]}
        def collect():
            stage_image.require_no_guest_processes()
            rows=idle.all_resources()
            need(all(r["phase"]=="destroyed" and r["requested_job"]!=job for r in rows),"native ledger not quiescent for exact quality")
            media=generation.paths(base,rd["image_sha256"])
            generation.verify_admission(maintenance,rows,media[0],rd["image_sha256"])
            old_receipt=generation._bundle_file(maintenance,media[2],read=True)[1]
            selection=generation._bundle_file(maintenance,old/"selection.json",read=True)[1]
            need(sha(old_receipt)==p["old_receipt_sha256"] and sha(selection)==p["old_selector_sha256"]
                 and rd["old_markers"][2]==p["old_spent_sha256"],"independently pinned predecessor changed")
            old_claim=CODE.parent/"core-serial-epoch3/automatic-first-consumed.json"
            provenance.read_pin(old_claim,p["old_spent_sha256"])
            native_sources={sources["dispatcher"]:CODE/"worker/tools/strix_pilot.py",
                            sources["state"]:CODE/"worker/tools/core_custody_epoch4/state.py",
                            sources["gate"]:CODE/"worker/tools/core_custody_epoch4/custody_transition_gate.py",
                            sources["witness"]:CODE/"worker/tools/core_custody_epoch4/custody_transition.py"}
            need(len(native_sources)==4 and all(sha(path.read_bytes())==sha_expected
                                              for sha_expected,path in native_sources.items()),"exact worker source drift")
            return draft({"scope":scope_data,"job_id":job,"name":"validation / quality","workflow_id":scope.WORKFLOW,
                          "escrow":escrow_raw,"e3_spent_sha256":p["old_spent_sha256"],
                          "worker_manifest":cfg["worker_manifest"],"interpreter":cfg["interpreter"]},
                         sources,canonical(maintenance.held_policy()),old_receipt,selection,str(stage_image.LEDGER))
        with custody_lock(maintenance,approved):
            with manager_lock(manager,runtime["manager_identity"]) if approved else nullcontext():
                native=collect()
                if not approved:
                    return {"kind":"exact-inactive-E4-selector-review-no-authority","execution_authority":False,
                            "publish_executed":False,"job_id":job,
                            "artifact_sha256":{k:sha(v) for k,v in native["artifacts"].items()},
                            "expected_approval_sha256_not_authority":native["expected_approval_sha256_not_authority"]}
                approval=read(ap,"first-launch-approval.json")
                request=read(ap,"selector-publication.json")
                manifest=read(ap,"imports.json")
                prove_decision(request,publication_sha,context_sha,evidence_sha,native,approval)
                pins=launch.DetachedLaunchPins(tuple(p["namespace_identity"]),tuple(p["worker_identity"]),
                      sha(approval),p["escrow_sha256"],cfg["worker_manifest"],cfg["interpreter"],p["old_spent_sha256"],
                      job,rd["worker_uid"],rd["worker_gid"],tuple(rd["worker_groups"]),
                      Path(runtime["custody_path"]),tuple(runtime["custody_identity"]),manager,tuple(runtime["manager_identity"]))
                exact,_=launch.bind_launch(pins,approval,escrow_raw,manifest)
                need(exact["scope"]==scope_data,"native route differs from genuine launch approval")
                def proof():
                    no_entry(PRIVATE/"approvals/launch-invocation.json")
                    check_no_claim(escrow,fd,attrs)
                    need(read(ap,"selector-evidence.json")==native_source and read(ap,"selector-publication.json")==request
                         and read(ap,"first-launch-approval.json")==approval and read(ap,"imports.json")==manifest
                         and read(es,f"issued-{job}.json")==escrow_raw,"native stage authority files drifted")
                    return True
                return publish({"observed_at":observed["read_at_unix"]},native,proof,fd,
                               maintenance,generation,image,collect,time.time)
    finally:
        for child in reversed(children):os.close(child)
        os.close(fd)


def main(argv):
    protected_cli(argv)
    cfg,files,ready=bootstrap(argv[2],argv[3])
    return operate(cfg,files,ready,argv[2],argv[4],argv[5] if argv[1]=="publish-inactive" else None)


if __name__=="__main__":
    try:print(canonical(main(sys.argv)).decode().strip())
    except Exception as error:
        detail=str(error) if type(error) is Refused else type(error).__name__
        print("E4 selector publisher stopped ("+detail+"); preserve any new artifacts.",file=sys.stderr)
        raise SystemExit(2) from None
