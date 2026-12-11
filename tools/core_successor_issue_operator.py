"""Bounded Core E4 issue-only operator. Preview never creates authority or files."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import ModuleType

ROOT=Path("/opt/runspindle-fleet/core-successor-epoch4-code")
LEGACY=ROOT.parent/"core-serial-epoch3/worker/tools/strix_core_epoch3_supervisor.py"
LEGACY_ISSUER=ROOT.parent/"tools/core_custody_epoch3/custody_transition_issuer.py"
OLD_CLAIM=ROOT.parent/"core-serial-epoch3/automatic-first-consumed.json"
PRIVATE=ROOT.parent/"core-successor-epoch4"
ENV={"PATH":"/usr/bin:/bin","LANG":"C.UTF-8"}
ROLE_MAP={"launcher.py":"worker_entry.py","worker.py":"tools/strix_pilot.py",
          "custody.py":"tools/core_custody_epoch4/custody_transition_gate.py",
          "host_helper.py":"tools/runner_fleet/host_helper.py","issuer.py":"tools/core_successor_issuer.py",
          "route.json":"fleet/direct-routes.json"}


class Refused(ValueError):
    pass


def need(ok,why):
    if not ok: raise Refused(why)


def hash_bytes(raw):
    return sha256(raw).hexdigest()


def canonical(value):
    return (json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode()


def valid_sha(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}",value) is not None


def parse(raw,fields):
    data=json.loads(raw)
    need(type(data) is dict and set(data)==set(fields.split()) and canonical(data)==raw,"invalid canonical evidence")
    return data


def input_context(raw,pin):
    need(valid_sha(pin) and hash_bytes(raw)==pin,"detached preview config differs")
    c=parse(raw,"version worker_manifest controller_manifest launch_manifest startup_config startup_source "
                "interpreter previous_launcher previous_issuer old_marker launch_bundle_source")
    need(type(c["version"]) is int and c["version"]==1
          and all(valid_sha(v) for k,v in c.items() if k!="version"),"wrong exact preview configuration")
    return c


def expected_approval_sha(policy,preflight):
    """Digest of the required shape; no approval bytes are returned or written."""
    return hash_bytes(canonical({"kind":"external-core-successor-issue-only","generation":4,
      "job_id":policy["job_id"],"policy_sha256":hash_bytes(canonical(policy)),
      "preflight_sha256":hash_bytes(canonical(preflight)),
      "launcher_sha256":policy["source_sha256"]["launcher.py"],
      "issuer_sha256":policy["issuer_sha256"]}))


def require_fresh(preflight,now):
    need(type(now) is int and all(type(preflight.get(k)) is int for k in (
         "read_only_snapshot_unix","github_snapshot_unix",))
         and 0<=now-preflight["read_only_snapshot_unix"]<=60
         and 0<=now-preflight["github_snapshot_unix"]<=30,"exact issue review expired")


def policy_contract(context_pin,config,files,scope,job_id):
    roles={k:files[v] for k,v in ROLE_MAP.items()}
    need(valid_sha(context_pin) and type(job_id) is int and job_id>0
         and all(valid_sha(v) for v in roles.values()) and roles["issuer.py"]!=config["previous_issuer"]
         and roles["launcher.py"]!=config["previous_launcher"],"source role replay or policy pin missing")
    return {"generation":4,"previous_generation":3,"job_id":job_id,"job_name":"validation / quality",
       "source_sha256":roles,"previous_launcher_sha256":config["previous_launcher"],
       "previous_issuer_sha256":config["previous_issuer"],"issuer_sha256":roles["issuer.py"],
       "preflight_policy_sha256":context_pin,"scope":scope,
       "expected_e3_marker_sha256":config["old_marker"],"current_e3_marker_sha256":config["old_marker"]}


def preview_contract(context_pin,config,files,scope,job_id,remaining,deferred,inspection,github_at,now):
    need(valid_sha(context_pin) and type(job_id) is int and job_id>0 and type(deferred) is int
          and type(remaining) is list and len(remaining)==8 and len(set(remaining))==8
          and all(type(v) is int and v>0 for v in remaining) and remaining[0]==job_id and deferred not in remaining
          and scope.keys()=={"repository","run_id","attempt","head_sha","workflow_blob","image_sha256"},
          "wrong exact first quality scope")
    need(type(inspection) is dict and inspection.get("ready_for_review") is True
          and inspection.get("current_attempt_first_quality_unassigned") is True
          and inspection.get("current_job")=="validation / quality"
          and inspection.get("execution_authority") is False
          and inspection.get("protected_queue_or_claim_mutation") is False,"native read-only readiness is not authority")
    preflight={"schema_version":1,"kind":"private-core-serial-preflight-no-authority",
       "requires_external_authorization":True,"live_eligible":False,"full_run_green":False,"deferred_job_unresolved":True,
       "generation":4,"detached_policy_sha256":context_pin,"read_only_snapshot_unix":inspection["read_at_unix"],
       "github_snapshot_unix":github_at,"scope":scope,"next_review_job_id":job_id,
       "remaining_serial_job_ids":remaining,"deferred_job_id":deferred}
    require_fresh(preflight,now)
    policy=policy_contract(context_pin,config,files,scope,job_id)
    return {"kind":"fresh-E4-issue-preview-requires-explicit-approval","execution_authority":False,
       "approved":False,"issue_executed":False,"protected_writes":False,
       "scope_for_explicit_approval":"Issue one immutable issue-only escrow for the exact first quality job; no launch, selector, activation, retry or other job.",
       "preflight":preflight,"policy":policy,"preflight_sha256":hash_bytes(canonical(preflight)),
       "policy_sha256":hash_bytes(canonical(policy)),"expected_approval_sha256_not_approval":expected_approval_sha(policy,preflight),
       "expires_at_unix":min(preflight["read_only_snapshot_unix"]+60,github_at+30)}


def load_source(name,path,raw):
    need(name not in sys.modules and os.fspath(path)==os.path.realpath(path),"unexpected code module or alias")
    obj=ModuleType(name);obj.__file__=str(path);sys.modules[name]=obj
    try:exec(compile(raw,str(path),"exec"),obj.__dict__)
    except BaseException:
        del sys.modules[name]
        raise
    return obj


def protected_environment(argv):
    need(os.geteuid()==0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode
          and dict(os.environ)==ENV and Path(__file__).resolve(strict=True)==ROOT/"issue/issue_once.py",
          "only reviewed isolated root E4 issue operator is supported")
    need(len(argv) in (4,5) and (argv[1],len(argv)) in (("preview",4),("issue",5))
          and all(valid_sha(x) for x in argv[2:]),"wrong bounded issue-only command")


def bootstrap(context_sha,script_sha):
    import fcntl,stat,struct
    def initial(path,expected,mode):
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
        with os.fdopen(fd,"rb") as f:
            s=os.fstat(fd)
            flags=struct.unpack("I",fcntl.ioctl(fd,0x80086601,struct.pack("I",0)))[0]
            need(path.resolve(strict=True)==path and s.st_uid==0 and s.st_nlink==1
                 and stat.S_ISREG(s.st_mode) and stat.S_IMODE(s.st_mode)==mode and flags&0x10
                 and "system.posix_acl_access" not in os.listxattr(fd) and 0<s.st_size<=65536,
                 "bootstrap leaf is not reviewed immutable root evidence")
            raw=f.read(65537)
            need(len(raw)==s.st_size and hash_bytes(raw)==expected,"bootstrap digest differs")
            return raw
    issue=ROOT/"issue"
    need(issue.resolve(strict=True)==issue,"issue package alias")
    initial(issue/"issue_once.py",script_sha,0o444)
    c=input_context(initial(issue/"preview-context.json",context_sha,0o400),context_sha)
    startup=ROOT/"startup/root_readiness.py"
    ready=load_source("_e4_issue_readiness_source",startup,initial(startup,c["startup_source"],0o444))
    ready.check_executable(Path("/usr/bin/python3").resolve(strict=True),c["interpreter"])
    fd=os.open(issue,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        ready.check_node(fd,directory=True,owner=0,mode=0o555)
        need(set(os.listdir(fd))=={"issue_once.py","preview-context.json"},"unreviewed issue package leaves")
    finally:os.close(fd)
    assets={}
    code_fd=os.open(ROOT,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        ready.check_node(code_fd,directory=True,owner=0,mode=0o755,immutable=False)
        for part in ("worker","controller","launch"):
            data=ready.read_leaf(code_fd,part+"-manifest.json",owner=0,limit=65536)
            assets[part]=ready.manifest(data,c[part+"_manifest"])
            d=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=code_fd)
            try:ready.check_tree(d,assets[part])
            finally:os.close(d)
    finally:os.close(code_fd)
    need(len(assets["worker"])==97 and len(assets["controller"])==2
          and assets["launch"]=={"one_quality_bundle.py":c["launch_bundle_source"]},"wrong staged E4 closures")
    sys.path[:0]=[str(ROOT/"worker"),str(ROOT/"controller")]
    return c,assets["worker"]


def live_preview(config_sha,c,files):
    from tools import core_successor_runtime_bootstrap as worker_boot, strix_core_one_job as old
    from tools import strix_manager_claim as gate, strix_core_serial_route as scope, strix_pilot
    from tools.runner_fleet.github_jobs import inventory,observe_push
    from root_observers import ReadOnlyGitHub
    # Historical root-controlled source is provenance, not E4 authority.
    for path,pin in ((LEGACY,c["previous_launcher"]),(LEGACY_ISSUER,c["previous_issuer"]),(OLD_CLAIM,c["old_marker"])):
        old.read_pin(path,pin)
    startup=ROOT/"startup/root_readiness.py"
    cc=subprocess.run(["/usr/bin/python3","-I","-S","-B",str(startup),"inspect-readiness",
             c["startup_config"],c["startup_source"]],env=ENV,cwd="/",timeout=45,
             stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True)
    snap=json.loads(cc.stdout)
    ready_cfg=json.loads(old.read_pin(ROOT/"startup/readiness.json",c["startup_config"],immutable=True))
    runtime=worker_boot._config((ROOT/"worker/worker-runtime.json").read_bytes())
    for k in ("manager","custody"):
        need(gate.manager_identity(runtime[k+"_path"])==runtime[k+"_identity"],"operational lock changed")
    route=strix_pilot.load_routes(ROOT/"worker/fleet/direct-routes.json")
    need(len(route)==1 and scope.scoped_route(route[0]),"wrong staged route")
    api=ReadOnlyGitHub("/usr/bin/gh",ready_cfg["gh"],ready_cfg["worker_uid"],ready_cfg["worker_gid"],
                       tuple(ready_cfg["worker_groups"]),scope.REPOSITORY)
    now=int(time.time())
    observed=observe_push(api,route[0],scope.RUN,statuses=("pending","queued","in_progress"),
                          actor_ids={strix_pilot.OWNER})
    prefix=f"/repos/{scope.REPOSITORY}/actions/runs/{scope.RUN}"
    rows=inventory(api,prefix+f"/attempts/{scope.ATTEMPT}/jobs","jobs")
    run=api("GET",prefix)
    queue=scope.verified_cohort(run,observed.workflow_blob,rows)
    ordered=sorted(scope.JOBS)
    remaining=ordered[1:]
    by_id={r["id"]:r for r in rows}
    need(len(rows)==11 and len(by_id)==11 and set(queue)=={scope.SPENT_JOB,*remaining}
         and all(by_id[j]["status"]=="completed" and by_id[j]["conclusion"]=="success"
                 and by_id[j]["runner_id"]==runner for j,runner in (
                   (runtime["baseline_job"],runtime["baseline_runner"]),
                   (runtime["prior_canary_job"],runtime["prior_canary_runner"]),)),
         "exact predecessor or first-quality queue assignment changed")
    mapped={"repository":scope.REPOSITORY,"run_id":scope.RUN,"attempt":scope.ATTEMPT,"head_sha":scope.HEAD,
            "workflow_blob":scope.WORKFLOW_BLOB,"image_sha256":ready_cfg["image_sha256"]}
    return preview_contract(config_sha,c,files,mapped,remaining[0],remaining,scope.SPENT_JOB,snap,now,int(time.time()))


def reviewed_issuance_inputs(plan, context, observed, policy_raw, preflight_raw, approval_raw, now):
    """Authority file bytes must already exist, independently approved and sealed."""
    need(plan["kind"]=="external-exact-issue-only-invocation" and type(plan["generation"]) is int
         and plan["generation"]==4 and plan["context_sha256"]==context
         and plan["job_id"]==observed["preflight"]["next_review_job_id"]
         and all(type(plan[k]) is int and plan[k]>0 for k in ("job_id","device","inode","lock_inode"))
         and all(valid_sha(plan[k]) for k in ("context_sha256","policy_sha256","preflight_sha256","approval_sha256")),
         "missing detached issuer invocation approval")
    policy=json.loads(policy_raw)
    old=json.loads(preflight_raw)
    require_fresh(old,now)
    require_fresh(observed["preflight"],now)
    times={"read_only_snapshot_unix","github_snapshot_unix"}
    exact=lambda r:{k:v for k,v in r.items() if k not in times}
    need(canonical(old)==preflight_raw and hash_bytes(preflight_raw)==plan["preflight_sha256"]
         and canonical(exact(old))==canonical(exact(observed["preflight"]))
         and canonical(policy)==policy_raw and hash_bytes(policy_raw)==plan["policy_sha256"]
         and canonical(policy)==canonical(observed["policy"])
         and hash_bytes(approval_raw)==plan["approval_sha256"]==expected_approval_sha(policy,old),
         "approved preflight, policy or issue-only approval differs")
    return old


def issue_once(c,files,observed,reviewed_plan_sha,context_sha):
    from tools import core_successor_issuer as installed, strix_core_one_job as original
    from tools import core_successor_runtime_bootstrap as worker_boot, strix_manager_claim as gate
    need(os.geteuid()==0 and valid_sha(reviewed_plan_sha)
         and observed["execution_authority"] is False and observed["issue_executed"] is False,
         "review-only evidence cannot authorize issuer invocation")
    fd=os.open(PRIVATE,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC)
    children=[]
    try:
        a=os.fstat(fd)
        installed._check_dir(fd,uid=0,mode=0o700,device=a.st_dev)
        need(Path(os.readlink(f"/proc/self/fd/{fd}"))==PRIVATE,"private authority directory is not exact")
        opts={"uid":0,"device":a.st_dev}
        ap=installed._open_dir(fd,"approvals",mode=0o500,**opts);children.append(ap)
        src=installed._open_dir(fd,"source",mode=0o500,**opts);children.append(src)
        es=installed._open_dir(fd,"escrow",mode=0o700,**opts);children.append(es)
        def read(where,name):return installed._read_file(where,name,immutable=True,**opts)
        raw=read(ap,"issue-invocation.json")
        need(hash_bytes(raw)==reviewed_plan_sha,"detached issuer invocation pin differs")
        plan=parse(raw,"kind generation context_sha256 job_id device inode lock_inode policy_sha256 preflight_sha256 approval_sha256")
        need((plan["device"],plan["inode"])==(a.st_dev,a.st_ino),"issuer authority namespace identity differs")
        def require_absent(where,name):
            try:os.stat(name,dir_fd=where,follow_symlinks=False)
            except FileNotFoundError:return
            raise Refused("launch authority or previous escrow already exists; preserve and stop")
        def gate_still_issue_only():
            require_absent(fd,"worker-activation.json")
            require_absent(ap,"first-launch-approval.json")
            require_absent(es,f"issued-{plan['job_id']}.json")
            try:
                claims=installed._open_dir(fd,"claims",mode=0o700,**opts)
            except FileNotFoundError:
                pass
            else:
                try:need(not os.listdir(claims),"an E4 claim already exists; preserve and stop")
                finally:os.close(claims)
            try:
                Path("/var/lib/runspindle-fleet/images/dispatcher-transition-epoch4").lstat()
            except FileNotFoundError:return
            raise Refused("E4 selector already exists; no issue attempt")
        def read_approvals():
            return read(ap,"policy.json"),read(ap,"preflight.json"),read(ap,"issue-approval.json")
        gate_still_issue_only()
        approvals=read_approvals()
        reviewed_issuance_inputs(plan,context_sha,observed,*approvals,int(time.time()))
        actual={role:read(src,role) for role in ROLE_MAP}
        need(all(hash_bytes(actual[role])==files[path] for role,path in ROLE_MAP.items()),
             "immutable private issuer source roles differ from staged worker")
        exact_path=PRIVATE/"source/issuer.py"
        need(os.stat("issuer.py",dir_fd=src,follow_symlinks=False).st_ino==exact_path.stat().st_ino,
             "private issuer executing inode differs")
        private=load_source("_root_reviewed_e4_issue_private_inode",exact_path,actual["issuer.py"])
        pins=private.ExternalIssuePins(plan["device"],plan["inode"],plan["lock_inode"],4,plan["job_id"],
                                        plan["approval_sha256"],plan["policy_sha256"],plan["preflight_sha256"])
        would_issue=private._review(pins,approvals[0],approvals[2],approvals[1],actual)
        runtime=worker_boot._config((ROOT/"worker/worker-runtime.json").read_bytes())
        def readback():
            gate_still_issue_only()
            need(read_approvals()==approvals,"sealed authority observations drifted")
            reviewed_issuance_inputs(plan,context_sha,observed,*approvals,int(time.time()))
            marker=original.read_pin(OLD_CLAIM,c["old_marker"])
            same_locks=all(gate.manager_identity(runtime[k+"_path"])==runtime[k+"_identity"]
                           for k in ("manager","custody"))
            need(same_locks and hash_bytes(marker)==c["old_marker"],"original lock or historical spent marker drift")
            return {"preflight_sha256":plan["preflight_sha256"],
                    "observed_at_unix":observed["preflight"]["github_snapshot_unix"],
                    "e3_spent_sha256":c["old_marker"],"operational_locks_unchanged":True}
        digest=private.issue_reviewed_release(fd,pins,readback,now_unix=int(time.time()))
        need(digest==hash_bytes(canonical(would_issue)),"issued escrow readback differs; preserve and stop")
        return {"kind":"one-exact-quality-issue-only-escrow","job_id":plan["job_id"],
                "escrow_sha256":digest,"execution_authority":False,"launch_executed":False,
                "issue_executed":True,"requires_separate_immutable_seal_and_readback":True}
    finally:
        for sub in reversed(children):os.close(sub)
        os.close(fd)


def main(argv):
    protected_environment(argv)
    c,files=bootstrap(argv[2],argv[3])
    fresh=live_preview(argv[2],c,files)
    if argv[1]=="preview":return fresh
    return issue_once(c,files,fresh,argv[4],argv[2])


if __name__=="__main__":
    try:print(canonical(main(sys.argv)).decode().strip())
    except Exception as exc:
        print("E4 issue operator refused ("+(str(exc) if type(exc) is Refused else type(exc).__name__)+")",file=sys.stderr)
        raise SystemExit(2) from None
