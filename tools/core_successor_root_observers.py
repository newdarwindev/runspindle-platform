"""Root-side Core E4 observers. This module never issues, registers or launches."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import stat
import subprocess
import time

from tools import core_post_canary_review as review
from tools import core_successor_issuer as issuer
from tools import core_successor_launcher as launch
from tools import strix_manager_claim as claim


class CoordinatorRefused(ValueError):
    pass


def _need(ok, message):
    if not ok:
        raise CoordinatorRefused(message)


def _hash(raw):
    return sha256(raw).hexdigest()


def _same(a,b):
    return claim.raw(a)==claim.raw(b)


def _scope(values):
    return {a:getattr(values,a) for a in (
        "repository","run_id","attempt","head_sha","workflow_blob","image_sha256",
    )}


def _first_quality(expected):
    _need(type(expected) is review.ReviewScope and len(expected.cohort)==9,
          "wrong finite first quality cohort size")
    pair=expected.cohort[1]
    _need(expected.cohort[0][1]=="validation / mutation_4"
          and pair[1]=="validation / quality" and expected.deferred[1]=="validation / auth_2"
          and _same(expected.guard,{"max_parallel":1,"memory_limit_bytes":7*(1<<30),
                                    "runtime_max_seconds":1500}),"wrong finite first quality scope")
    return pair


@dataclass(frozen=True)
class ReviewAnchors:
    expected: review.ReviewScope
    claims_fd: int
    claim_dir_identity: tuple[int,int]
    owner: int
    approval_sha256: str
    escrow_sha256: str
    closure_sha256: str
    interpreter_sha256: str
    spent_before_sha256: str

    def bound(self):
        job_id,name=_first_quality(self.expected)
        _need(all(claim.pin(x) for x in (self.approval_sha256,self.escrow_sha256,self.closure_sha256,
                                      self.interpreter_sha256,self.spent_before_sha256)),"detached roots absent")
        return {"kind":"external-core-successor-first-quality-launch","generation":4,
                "job_id":job_id,"job_name":name,"scope":_scope(self.expected),"escrow_sha256":self.escrow_sha256,
                "installed_manifest_sha256":self.closure_sha256,"interpreter_sha256":self.interpreter_sha256,
                "spent_before_sha256":self.spent_before_sha256,"guard":self.expected.guard}

    def claim_name(self):
        scope=_scope(self.expected)
        return "consumed-"+_hash(claim.raw({"scope":scope,"job":_first_quality(self.expected)[0]}))+".json"

    def request_sha256(self):
        return _hash(claim.raw({"action":"exact-first-quality-only","approval":self.approval_sha256,
                               "escrow":self.escrow_sha256,"scope":self.bound()}))

    def check_claim_dir(self):
        device,inode=self.claim_dir_identity
        info=issuer._check_dir(self.claims_fd,uid=self.owner,mode=0o700,device=device)
        _need(info.st_ino==inode,"exact claim-directory identity drift")
        return device

    def require_unspent(self):
        self.check_claim_dir()
        try:
            os.stat(self.claim_name(),dir_fd=self.claims_fd,follow_symlinks=False)
        except FileNotFoundError:
            return
        raise CoordinatorRefused("already consumed; no queue handoff or retries")

    def observed_claim(self):
        device=self.check_claim_dir()
        raw=issuer._read_file(self.claims_fd,self.claim_name(),uid=self.owner,device=device,immutable=False)
        want={"kind":"durable-single-core-successor-claim","generation":4,
              "request_sha256":self.request_sha256(),"scope":_scope(self.expected),
              "job_id":_first_quality(self.expected)[0]}
        _need(raw==claim.raw(want),"claim root bytes or detached request drift")
        return _hash(raw)


@dataclass(frozen=True)
class RootObservers:
    """Explicitly bind trusted immutable-source evidence readers in the root wrapper."""
    anchors: ReviewAnchors
    read_github: object
    read_ledger: object
    read_sealed_archive: object
    read_spent: object
    read_idle_and_capacity: object
    read_custody: object
    read_runner_absent: object
    now: object

    def _observe(self,after):
        scope=self.anchors.expected
        wanted=_first_quality(scope)[0]
        seen_at=self.now()
        _need(type(seen_at) is int and seen_at>0,"invalid native observation clock")
        run,blob,attempt=self.read_github()
        resources=self.read_ledger()
        _need(type(resources) is list and all(type(r) is dict and r.get("phase")=="destroyed"
                                             for r in resources),"unsettled native fleet ledger")
        _need(type(attempt) is list,"missing exact attempt listing")
        owners={row["id"]:row for row in attempt}
        jobs=(scope.cohort[0][0],wanted) if after else (scope.cohort[0][0],)
        teardowns={}
        for job in jobs:
            matches=[r for r in resources if type(r.get("requested_job")) is int and r["requested_job"]==job]
            _need(len(matches)==1,"ambiguous or missing native ledger resource for success")
            resource=matches[0]
            teardowns[job]=review.TeardownEvidence(resource,self.read_sealed_archive(resource["id"]))
        if not after:
            _need(not any(row.get("requested_job")==wanted for row in resources),
                  "queued quality has previous native ledger evidence")
        capacity=self.read_idle_and_capacity()
        _need(self.read_custody(resources) is True,"independent native image/custody verification failed")
        proof=review.review(scope,run,blob,attempt,teardowns,spent_marker_bytes=self.read_spent(),
                            observed_host_guard=scope.guard,host_idle_verified=True)
        _need(proof["completed_serial_job_ids"]==jobs and
              (after or proof["next_review_job_id"]==wanted),"serial prefix or quality job drift")
        now=self.now()
        _need(type(now) is int and 0<=now-seen_at<=30,"independent root snapshot expired during observation")
        return owners[wanted],teardowns,capacity,seen_at

    def queue(self):
        self.anchors.require_unspent()
        source,_,capacity,seen_at=self._observe(False)
        # Normalize a verified unassigned null, never a positive or boolean runner.
        value={"job_id":source["id"],"job_name":source["name"],"scope":_scope(self.anchors.expected),
               "status":source["status"],"runner_id":0,"seen_at":seen_at,"guard":self.anchors.expected.guard,
               "custody_state":"verified","idle_count":0,"capacity":capacity}
        launch._verify_queue_readback(value,self.anchors.bound(),self.now())
        self.anchors.require_unspent()
        return value

    def terminal(self):
        claim_sha=self.anchors.observed_claim()
        row,evidence,_,seen_at=self._observe(True)
        archive=evidence[row["id"]]
        _need(self.read_runner_absent(row["runner_id"],row["runner_name"]) is True,
              "independent GitHub registration-removal readback missing")
        value={"job_id":row["id"],"scope":_scope(self.anchors.expected),"claim_sha256":claim_sha,
               "terminal":row["conclusion"],"runner_id":row["runner_id"],
               "ledger_runner_id":archive.resource["details"]["runner_id"],"guest_stopped":True,
               "payload_disposed":True,"runner_removed":True,"sealed_custody_verified":True}
        launch._terminal(value,self.anchors.bound(),self.anchors.observed_claim())
        now=self.now()
        _need(type(now) is int and 0<=now-seen_at<=30,"terminal independent readback expired")
        return value


class ReadOnlyGitHub:
    """Use the already enrolled reduced account; argv never selects a write verb."""
    def __init__(self, executable, expected_sha, uid, gid, groups, repository):
        self.executable=Path(executable)
        self.expected_sha=expected_sha
        self.uid,self.gid,self.groups=uid,gid,groups
        self.repository=repository

    def __call__(self, method, path, expected=200, *, include=False, etag=None):
        _need(os.geteuid()==0 and method=="GET" and expected==200 and not(etag or include)
              and type(path) is str and path.startswith("/repos/"+self.repository+"/")
              and not any(x in path for x in ("\n","\r","/../","%2f","%2F")),
              "root observer only performs bounded repository GET")
        account=pwd.getpwuid(self.uid)
        st=self.executable.stat()
        _need(self.uid>0 and account.pw_gid==self.gid and self.executable.is_absolute()
              and self.executable.resolve(strict=True)==self.executable and st.st_uid==0
              and stat.S_ISREG(st.st_mode) and not st.st_mode&0o022
              and _hash(self.executable.read_bytes())==self.expected_sha,"read-only GitHub executable or UID drift")
        out=subprocess.run([str(self.executable),"api","--hostname","github.com","--method","GET",path],
            user=self.uid,group=self.gid,extra_groups=list(self.groups),cwd="/",timeout=18,
            env={"HOME":account.pw_dir,"USER":account.pw_name,"PATH":"/usr/bin:/bin",
                 "LANG":"C.UTF-8","GH_PROMPT_DISABLED":"1"},stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            check=False)
        _need(out.returncode==0 and 0<len(out.stdout)<=8*1024*1024,"GitHub read-only observation failed")
        return json.loads(out.stdout)


def verify_controller_package(directory_fd, manifest_raw, wanted_sha256, identity):
    """Read-only protected root closure check; never creates authorization."""
    _need(os.geteuid()==0 and claim.pin(wanted_sha256) and _hash(manifest_raw)==wanted_sha256,
          "independently pinned controller manifest required")
    value=json.loads(manifest_raw)
    _need(type(value) is dict and set(value)=={"schema_version","files"}
          and type(value["schema_version"]) is int and value["schema_version"]==1
          and claim.raw(value)==manifest_raw and type(value["files"]) is dict
          and set(value["files"])=={"root_observers.py","tools/core_post_canary_review.py"}
          and all(claim.pin(x) for x in value["files"].values()),"closed controller source mismatch")
    path=Path(os.readlink(f"/proc/self/fd/{directory_fd}"))
    _need(path.name=="controller" and path.parent.name=="core-successor-epoch4-code"
          and Path(__file__).resolve(strict=True)==path/"root_observers.py","different controller source root")
    launch.verify_closed_tree(directory_fd,value["files"],identity=identity)
    return True


def bind_native(anchors, api, worker, stage_image, generation, archive_reader, maintenance,
                verify_storage, read_spent, route):
    """Bind already source-pinned native modules. No root command or launch is exported.

    The unregistered protected wrapper supplies exact installed modules,
    source/admin pins and detached typed anchors, never packet-provided callables.
    """
    _need(os.geteuid()==0 and type(anchors) is ReviewAnchors and anchors.owner==0
          and type(api) is ReadOnlyGitHub and not maintenance.test_only,"requires reviewed native root observer")
    scope=anchors.expected
    _need((route.repository,route.repository_id,route.workflow_id,route.workflow_blob)==
          (scope.repository,scope.repository_id,scope.workflow_id,scope.workflow_blob)
          and api.repository==scope.repository,"outside exact native route")
    pref=f"/repos/{scope.repository}/actions"
    def github():
        from tools.runner_fleet.github_jobs import observe_push,inventory
        attempt=observe_push(api,route,scope.run_id,
              statuses=("pending","queued","in_progress","completed"),actor_ids={worker.OWNER})
        run=api("GET",f"{pref}/runs/{scope.run_id}")
        rows=inventory(api,f"{pref}/runs/{scope.run_id}/attempts/{scope.attempt}/jobs","jobs")
        return run,attempt.workflow_blob,rows

    def idle_capacity():
        stage_image.require_no_guest_processes()
        out=worker.observe_capacity(stage_image.LEDGER,verify_storage)
        return {"root_free":out["root_free"],"fleet_free":out["filesystem_free"],
                "thin_pool_free":out["pool_free"],"memory_available":out["available_memory"],
                "thin_mode":"rw","metadata_bp":int(out["pool_metadata_percent"]*100)}

    def custody(rows):
        paths=generation.paths(maintenance.lock_path.parent,scope.image_sha256)
        with maintenance.locked(exclusive=False,participant="state"):
            generation.verify_admission(maintenance,rows,paths[0],scope.image_sha256)
        return True

    def runner_absent(runner_id,name):
        from tools.runner_fleet.github_jobs import inventory
        rows=inventory(api,f"{pref}/runners","runners")
        return not any(type(row) is not dict or row.get("id")==runner_id or row.get("name")==name for row in rows)

    return RootObservers(anchors,github,stage_image.ReadOnlyStagingLedger(stage_image.LEDGER).all_resources,
            archive_reader,read_spent,idle_capacity,custody,runner_absent,lambda:int(time.time()))
