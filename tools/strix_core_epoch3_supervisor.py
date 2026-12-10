"""Bounded operator-started automatic Core qualification, not the fleet service.

Only the reviewed exact watcher candidate may reach the original serial
worker. A separate root-owned receipt records this epoch's one attempt; the
old one-shot claim and ordinary fleet service are never modified.
"""
import grp
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import socket
import stat
import subprocess
import sys
from types import SimpleNamespace

ROOT = Path("/opt/runspindle-fleet/core-serial-epoch3")
SOURCE = ROOT / "worker"
SCRIPT = SOURCE / "tools/strix_core_epoch3_supervisor.py"

if __name__ == "__main__":
    if Path(__file__) != SCRIPT or SCRIPT.resolve(strict=True) != SCRIPT:
        raise SystemExit("not the reviewed installed epoch-3 supervisor")
    sys.path[:0] = [str(SOURCE), str(Path("/opt/runspindle-fleet/tools"))]


from tools import strix_core_one_job as custody, strix_core_serial_route as scope, strix_manager_claim as gate
from tools import strix_core_custody_launcher as startup, strix_pilot as worker
from tools.runner_fleet.github_jobs import Route

HELD = ROOT / "automatic-first-consumed.json"
TARGET = 149039842000
ARCHIVED_EPOCH = Path("/var/lib/runspindle-fleet/images/dispatcher-transition-v2")
ACTIVE = Path("/opt/runspindle-fleet/custody-v2-epoch3/active-core-transition.json")
SELECTOR = ARCHIVED_EPOCH.with_name("dispatcher-transition-epoch3") / "selection.json"
OLD_CLAIM = scope.ONE_SHOT_CLAIM
E2_PRIOR = Path("/opt/runspindle-fleet/core-serial-epoch2/automatic-first-consumed.json")
E2_PRIOR_SHA = "b07c598a1afe296472cbc06c14ab2eb8d28885738633a9a5aba48a36d8a3f391"
E2_PLAN_SHA = "9dda265441d312ba27002de9f6c3f84255b8e6cf766150d877d699b56f2b4a5a"
E2_SELECTOR = ARCHIVED_EPOCH.with_name("dispatcher-transition-epoch2") / "selection.json"
E2_SELECTOR_SHA = "dd22d73e5712c68a7ca655a877a8b05bf57195c7b5e8506045d594cda6506ce9"
MANAGER = Path("/home/standard/.local/state/runspindle-fleet/manager.lock")
FLOWS = Route(scope.REPOSITORY,scope.REPOSITORY_ID,scope.WORKFLOW,scope.WORKFLOW_BLOB)


def require(ok, why):
    if not ok:
        raise scope.Refused(why)


def review(raw):
    v = json.loads(raw)
    require(type(v) is dict and raw==scope.canonical(v) and set(v)=={
        "epoch","target","activation_sha256","selector_sha256","source_closure","manager_lock_identity","prior_e2_sha256"}, "malformed epoch-3 plan")
    require(type(v["epoch"]) is int and v["epoch"]==3 and v["target"]==TARGET
       and all(custody.digest(v[k]) for k in ("activation_sha256","selector_sha256")), "epoch target differs")
    require(type(v["source_closure"]) is dict and str(SCRIPT) in v["source_closure"]
       and 20<len(v["source_closure"])<=256, "incomplete measured epoch source closure")
    require(v["prior_e2_sha256"]==E2_PRIOR_SHA,"wrong historical E2 provenance")
    mgr=v["manager_lock_identity"]
    require(type(mgr) is list and len(mgr)==5 and all(type(i) is int and i>=0 for i in mgr),
            "invalid independently reviewed manager lock identity")
    return v


def previous_no_authority(raw):
    require(sha256(raw).hexdigest()==E2_PRIOR_SHA,"historical E2 marker changed")
    j=json.loads(raw)
    require(j.get("epoch")==2 and j.get("job_id")==TARGET and j.get("run_id")==scope.RUN
            and j.get("attempt")==scope.ATTEMPT and j.get("plan_sha256")==E2_PLAN_SHA,
            "historical E2 marker identity changed")
    # This is a spent marker, not a grant. Only current E3 pins and action-
    # time release can ever authorize a new automatic qualification.


def installation(plan_sha, *, staged=False):
    plan=review(custody.read_pin(ROOT/"plan.json",plan_sha,immutable=True))
    for path,pin in plan["source_closure"].items():
        p=Path(path)
        require(p.is_relative_to(ROOT) or p.is_relative_to(Path("/opt/runspindle-fleet/tools/core_custody_epoch3"))
            or p.is_relative_to(ACTIVE.parent),"unexpected epoch source path")
        # Only this exact tracked empty package marker is a legal zero-byte file.
        if p==SOURCE/"tools/strix_ordinary/__init__.py":
            require(pin==custody.EMPTY_PACKAGE_SHA256,"epoch package marker pin differs")
            custody.root_path(p.parent)
            s=p.lstat()
            require(s.st_uid==0 and stat.S_ISREG(s.st_mode) and s.st_nlink==1 and not s.st_mode&0o022
                and "system.posix_acl_access" not in os.listxattr(p) and not p.is_symlink() and p.is_file() and not p.read_bytes(),"untrusted epoch package marker")
        else:
            custody.read_pin(p,pin)
    require(gate.manager_identity(MANAGER)==plan["manager_lock_identity"],"manager lock identity differs")
    old=custody.read_pin(OLD_CLAIM,scope.SPENT_CLAIM_SHA)
    scope.spent_scope(old)
    prior=custody.read_pin(E2_PRIOR,E2_PRIOR_SHA)
    previous_no_authority(prior)
    custody.read_pin(E2_SELECTOR,E2_SELECTOR_SHA,immutable=True)
    require(not HELD.exists() and not HELD.is_symlink(),"epoch-3 first attempt already consumed")
    if staged:
        require(not any(os.path.lexists(p) for p in (ACTIVE,SELECTOR.parent,ROOT/"supervisor.lock")),
                "epoch-3 stage is not inert")
        return plan
    require(ACTIVE.is_file() and not ACTIVE.is_symlink(),"no approved epoch-3 activation")
    selected=json.loads(custody.read_pin(SELECTOR,plan["selector_sha256"],immutable=True))
    activation=json.loads(custody.read_pin(ACTIVE,plan["activation_sha256"],immutable=True))
    require(selected["epoch"]==3 and selected["job_cohort"]==scope.COHORT
         and activation["selector_sha256"]==plan["selector_sha256"],"wrong epoch selection authority")
    return plan


def first(run, rows, job_inventory, claim_raw):
    """Apply the normal queue's min-eligible/FIFO rule only to the reviewed run."""
    def choose(_routes,_cursor,*,exclude):
        ids=sorted(j["id"] for j in job_inventory if (0,scope.RUN,j["id"]) not in exclude)
        return (0,scope.RUN,ids[0]) if ids else None
    pick=scope.pick_existing(choose,[FLOWS],0,run=run,workflow_blob=scope.WORKFLOW_BLOB,
                             rows=rows,claim_raw=claim_raw)
    require(pick==scope.Selection("serial-core",(0,scope.RUN,TARGET)),
        "first automatic exact mutation_4 is not next; no fallback")
    return pick.item[2]


def mark_once(directory, plan_digest, selected):
    require(selected==TARGET and custody.digest(plan_digest),"wrong first-attempt evidence")
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        try:
            record=os.open(HELD.name,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW|os.O_CLOEXEC,0o400,dir_fd=fd)
        except FileExistsError as error:
            raise scope.Refused("epoch-3 first attempt already consumed") from error
        raw=scope.canonical({"epoch":3,"run_id":scope.RUN,"attempt":scope.ATTEMPT,
            "job_id":selected,"plan_sha256":plan_digest,"prior_claim_sha256":scope.SPENT_CLAIM_SHA,
            "historical_e2_sha256":E2_PRIOR_SHA})
        with os.fdopen(record,"wb") as f:
            f.write(raw);f.flush();os.fsync(f.fileno())
        os.fsync(fd)
        return sha256(raw).hexdigest()
    finally:
        os.close(fd)


def exact_observations():
    backend=worker.api
    prefix=f"/repos/{scope.REPOSITORY}/actions/"
    run=backend("GET",prefix+f"runs/{scope.RUN}")
    attempt, inventory=worker.queued_jobs(backend,FLOWS,scope.RUN,actor_ids={worker.OWNER})
    require(attempt.workflow_blob==scope.WORKFLOW_BLOB,"required admitted workflow blob changed")
    rows=backend("GET",prefix+f"runs/{scope.RUN}/attempts/{scope.ATTEMPT}/jobs?per_page=100")["jobs"]
    return run,rows,inventory


def service_child(mode, plan, claim_raw, root_channel=None):
    require(os.geteuid()==pwd.getpwnam("standard").pw_uid
            and grp.getgrnam("runspindle-fleet").gr_gid in os.getgroups(),"wrong legacy worker service identity")
    startup.prepare_worker_startup_imports(custody.read_pin)
    custody.prepare_archive_wire(worker)
    custody.check_archive_authorization()
    run,rows,inventory=exact_observations()
    # The original claim is root-only. Do not change permissions to let the
    # worker read it; the authenticated supervisor passes its exact pinned bytes.
    scope.spent_scope(claim_raw)
    selected=first(run,rows,inventory,claim_raw)
    args=SimpleNamespace(lane="direct",route=FLOWS,run_id=scope.RUN,job_id=selected)
    helper_source = custody.read_pin(startup.V1_TOOLS/"runner_fleet/host_helper.py",
                                    startup.LEGACY_IMPORTS["host_helper"])
    require(worker.STANDARD_GUEST_MEMORY_LIMIT==scope.GUARD["memory_limit_bytes"]
          and b'"RuntimeMaxSec=1500"' in helper_source,"fixed memory or lifetime guard differs")
    scope.prepare_child(custody.read_pin,args,FLOWS,run,scope.WORKFLOW_BLOB,rows,host_guard=scope.GUARD)
    # The module is loaded only through fixed checked root source closure.
    from core_custody_epoch3 import custody_coexistence as boot
    m=boot.v1_custody.ImageMaintenance.production()
    require(not m.test_only,"unexpected disposable custody backend")
    from runner_fleet.stage_image import ReadOnlyStagingLedger, require_no_guest_processes
    ledger = ReadOnlyStagingLedger(boot.PRODUCTION_LEDGER)
    history=ledger.all_resources()
    require(all(row["phase"]=="destroyed" for row in history),"ordinary serial ledger is not idle")
    require(not any(row["requested_job"]==TARGET for row in history),"prior mutation_4 ledger evidence: no new attempt")
    require_no_guest_processes()
    state=boot.prepare_candidate(m,plan["activation_sha256"],
            executing_dispatcher=Path(worker.__file__),v2_root=ACTIVE.parent)
    require(state.gate.expected_selector_sha256==plan["selector_sha256"],"epoch readback drift")
    if mode=="observe":
        return scope.canonical({"job_id":selected})
    require(mode=="launch","unsupported child entry")
    require(root_channel is not None,"serial claim channel absent")
    plan_sha=sha256(scope.canonical(plan)).hexdigest()
    return worker.run(args,core_transition=state,
        serial_claim_gate=lambda: gate.check_before_admission(root_channel,plan_sha))


def child(mode,plan,claim_raw):
    u=pwd.getpwnam("standard");g=grp.getgrnam("runspindle-fleet").gr_gid
    env={"HOME":u.pw_dir,"USER":u.pw_name,"PATH":"/usr/bin:/bin","LANG":"C.UTF-8","GH_PROMPT_DISABLED":"1"}
    a,b=socket.socketpair()
    with a,b:
        command=["/usr/bin/python3","-I","-B",str(SCRIPT),mode,str(b.fileno())]
        return subprocess.run(command,input=scope.canonical({"plan":plan,
          "prior_claim":claim_raw.decode("ascii")}),env=env,cwd="/",
            user=u.pw_uid,group=u.pw_gid,extra_groups=[g],pass_fds=(b.fileno(),),
            timeout=75 if mode=="observe" else None,check=True,
            stdout=subprocess.PIPE if mode=="observe" else None)


def launch_locked(plan, old, plan_sha):
    """The existing worker acquires/retains the exact manager lock before claim."""
    u=pwd.getpwnam("standard");g=grp.getgrnam("runspindle-fleet").gr_gid
    env={"HOME":u.pw_dir,"USER":u.pw_name,"PATH":"/usr/bin:/bin","LANG":"C.UTF-8","GH_PROMPT_DISABLED":"1"}
    parent,peer=gate.channel_pair()
    with parent,peer:
        argv=["/usr/bin/python3","-I","-B",str(SCRIPT),"launch",str(peer.fileno())]
        with subprocess.Popen(argv,stdin=subprocess.PIPE,env=env,cwd="/",user=u.pw_uid,
                              group=u.pw_gid,extra_groups=[g],pass_fds=(peer.fileno(),)) as p:
            peer.close()
            try:
                p.stdin.write(scope.canonical({"plan":plan,"prior_claim":old.decode("ascii")}))
                p.stdin.close()
                gate.authorizes(parent,pid=p.pid,uid=u.pw_uid,gid=u.pw_gid,path=MANAGER,
                    expected=plan["manager_lock_identity"],scope_digest=plan_sha,
                    create_claim=lambda: mark_once(ROOT,plan_sha,TARGET))
            finally:
                # If missing/spoofed/no lock or child death, there is no ack.
                # The child will refuse before reservation and release its lock.
                parent.close()
            code=p.wait()
            if code:
                raise subprocess.CalledProcessError(code,argv)
            return code


def supervise(plan_sha):
    require(os.geteuid()==0,"operator supervisor requires root")
    plan=installation(plan_sha)
    with custody.supervisor_lock(ROOT):
        old=custody.read_pin(OLD_CLAIM,scope.SPENT_CLAIM_SHA)
        scope.spent_scope(old)
        observed=json.loads(child("observe",plan,old).stdout)
        require(installation(plan_sha)==plan,"approved epoch changed before attempt")
        require(observed=={"job_id":TARGET},"observed task differs")
        # No loop or retry: the launch child, not this observer,
        # proves it owns the kernel lock before the one marker write.
        return launch_locked(plan,old,plan_sha)


def main(argv):
    require(Path(__file__)==SCRIPT,"not the reviewed installed epoch-3 supervisor")
    if len(argv)==2 and argv[0] in ("inspect-staged","inspect"):
        staged=argv[0]=="inspect-staged"
        installation(argv[1],staged=staged)
        print("epoch-3 source stage exact and inert" if staged else "epoch-3 packet safe to inspect; no writes")
        return 0
    if len(argv)==2 and argv[0]=="run-first":
        return supervise(argv[1])
    if len(argv)==2 and argv[0] in ("observe","launch"):
        custody.require_root_channel(os.dup(int(argv[1])))
        raw=sys.stdin.buffer.read(1_048_576)
        request=json.loads(raw)
        require(type(request) is dict and set(request)=={"plan","prior_claim"} and raw==scope.canonical(request),
                "invalid supervisor request")
        plan=review(scope.canonical(request["plan"]))
        old=request["prior_claim"].encode("ascii")
        scope.spent_scope(old)
        with socket.socket(fileno=int(argv[1])) as channel:
            value=service_child(argv[0],plan,old,channel if argv[0]=="launch" else None)
        if argv[0]=="observe":
            sys.stdout.buffer.write(value);return 0
        return value
    raise SystemExit("inspect-staged, inspect, or run-first with separately approved exact plan")


if __name__=="__main__":
    sys.exit(main(sys.argv[1:]))
