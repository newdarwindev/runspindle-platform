"""Separate one-quality E4 launch contract. No CLI, issuance, file writes or retries."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

from tools import core_successor_issuer as issuer
from tools import core_successor_launcher as launcher
from tools import core_successor_provider_binding as provider
from tools import strix_manager_claim as claim


CODE_ROOT=Path("/opt/runspindle-fleet/core-successor-epoch4-code")
ROLE_PATHS={"launcher.py":"worker_entry.py","worker.py":"tools/strix_pilot.py",
 "custody.py":"tools/core_custody_epoch4/custody_transition_gate.py",
 "host_helper.py":"tools/runner_fleet/host_helper.py","issuer.py":"tools/core_successor_issuer.py",
 "route.json":"fleet/direct-routes.json"}
STATE="tools/core_custody_epoch4/state.py"
WITNESS="tools/core_custody_epoch4/custody_transition.py"
PRESERVED=("image_sha256","image_identity","manifest_sha256","manifest_identity","directory_identity",
           "custody_lock","legacy_boundary")


class LaunchBundleRefused(ValueError):
    pass


def require(ok, why):
    if not ok:
        raise LaunchBundleRefused(why)


def sha(b):
    return sha256(b).hexdigest()


def same(a,b):
    return claim.raw(a)==claim.raw(b)


def json_record(raw):
    data=json.loads(raw)
    require(type(data) is dict and claim.raw(data)==raw,"noncanonical detached artifact")
    return data


def evidence_only(source_tree, predecessor_e3_readback_sha256, readiness, *, exact_marker_pin,
                  actual_worker_manifest_pin, detached_source_manifest_pin):
    """Independent review output; deliberately incapable of becoming authority."""
    clean=(type(readiness) is dict and readiness.get("ready_for_review") is True
           and readiness.get("execution_authority") is False
           and readiness.get("current_job")=="validation / quality"
           and readiness.get("current_attempt_first_quality_unassigned") is True
           and readiness.get("protected_queue_or_claim_mutation") is False)
    require(clean and claim.pin(exact_marker_pin) and predecessor_e3_readback_sha256==exact_marker_pin
          and claim.pin(actual_worker_manifest_pin) and claim.pin(detached_source_manifest_pin),
          "missing independent E3 or evidence-only quality readiness")
    f=json_record(source_tree)
    require(set(f)=={"schema_version","files"} and type(f["schema_version"]) is int
          and f["schema_version"]==1 and type(f["files"]) is dict
          and launcher._REQUIRED_CODE<=f["files"].keys()
          and all(claim.pin(f["files"][x]) for x in (*ROLE_PATHS.values(),STATE,WITNESS))
          and sha(source_tree)==actual_worker_manifest_pin,"different exact staged worker manifest")
    return {"kind":"exact-E4-launch-review-no-authority","authorized":False,"may_issue":False,
            "may_publish_selector":False,"may_launch":False,"required_latest_job":"validation / quality",
            "immutable_worker_manifest_sha256":actual_worker_manifest_pin,
            "independently_reviewed_controller_manifest_sha256":detached_source_manifest_pin,
            "previous_marker_sha256":exact_marker_pin,"staged_issuer_sha256":f["files"][ROLE_PATHS["issuer.py"]],
            "staged_six_role_sources":{role:f["files"][leaf] for role,leaf in ROLE_PATHS.items()}}


@dataclass(frozen=True)
class OutsideLaunch:
    """Only separately reviewed immutable external bytes may supply these pins."""
    launch: launcher.DetachedLaunchPins
    activation: provider.DetachedProviderPins
    record_sha256: str
    writer_sha256: str
    predecessor_selector_sha256: str
    predecessor_receipt_sha256: str
    rollback_sha256: str
    inspector_sha256: str
    workflow_id: int


def inspect_issue_inputs(issue_pins, policy_raw, approval_raw, preflight_raw, reviewed_six_sources):
    """Existing issuer validation only; never calls issue_reviewed_release."""
    would_issue=issuer._review(issue_pins,policy_raw,approval_raw,preflight_raw, reviewed_six_sources)
    require(would_issue["execution_authority"] is False,"issuer returned an authority instead of escrow")
    return {"kind":"inspected-issuer-inputs-no-mutation","job_id":would_issue["job_id"],
            "issuer_source_sha256":would_issue["issuer_sha256"],
            "preflight_sha256":would_issue["preflight_sha256"],
            "would_be_escrow_sha256":sha(claim.raw(would_issue)),"issue_executed":False,
            "execution_authority":False}


def validate_installed(pins, approval, escrow, manifest, active, selector, record, writer, old_selector,
                       old_receipt, old_policy, rollback, inspector):
    """Validate deployed read-only inputs. This function never opens or writes paths."""
    require(type(pins) is OutsideLaunch and type(pins.activation) is provider.DetachedProviderPins,
            "detached authority envelope required")
    bound,files=launcher.bind_launch(pins.launch,approval,escrow,manifest)
    a=pins.activation
    require(sha(active)==a.activation_sha256 and sha(selector)==a.new_selector_sha256
           and sha(record)==pins.record_sha256 and sha(writer)==pins.writer_sha256
           and sha(old_selector)==pins.predecessor_selector_sha256==a.previous_selector_sha256
           and sha(old_receipt)==pins.predecessor_receipt_sha256
           and sha(rollback)==pins.rollback_sha256 and sha(inspector)==pins.inspector_sha256,
           "independent selector, provenance, readiness or rollback pins drift")
    request=sha(claim.raw({"action":"exact-first-quality-only","approval":pins.launch.approval_sha256,
                           "escrow":pins.launch.escrow_sha256,"scope":bound}))
    require(request==a.request_sha256 and a.launch_approval_sha256==pins.launch.approval_sha256
           and a.approved_job_id==bound["job_id"] and a.worker_sha256==files[ROLE_PATHS["worker.py"]]
           and a.state_sha256==files[STATE],"activation is not the sealed exact request")
    provider._activation(a,active)

    s=json_record(selector); old=json_record(old_selector)
    r=json_record(record); writer_data=json_record(writer); v1=json_record(old_receipt)
    old_writer=json_record(old_policy)
    scope=bound["scope"]
    require(type(old["epoch"]) is int and old["epoch"]==3
          and sha(old_receipt)==old["legacy_receipt_sha256"]
          and v1["writer_policy_sha256"]==sha(old_policy)
          and old_writer["source_participants"]["dispatcher"]==old["legacy_dispatcher_sha256"],
          "original v1 and historical E3 provenance do not agree")
    claimed=old_writer["source_participants"]
    new_policy=old_writer|{"source_participants":claimed|{
        "dispatcher":files[ROLE_PATHS["worker.py"]],"state":files[STATE]}}
    verifier=sha(claim.raw({"custody_transition_gate.py":files[ROLE_PATHS["custody.py"]],
                            "custody_transition.py":files[WITNESS]}))
    candidate={"dispatcher_sha256":files[ROLE_PATHS["worker.py"]],"verifier_sha256":verifier,
               "writer_policy_sha256":pins.writer_sha256}
    require(set(s)=={"epoch","record_sha256","legacy_receipt_sha256","legacy_dispatcher_sha256",
                    "dispatcher_sha256","verifier_sha256","writer_policy_sha256","job_cohort",
                    "predecessor_selector_sha256","launch_approval_sha256"}
          and same(writer_data,new_policy) and s.get("record_sha256")==pins.record_sha256
          and s.get("predecessor_selector_sha256")==pins.predecessor_selector_sha256
          and s.get("launch_approval_sha256")==pins.launch.approval_sha256
          and type(s.get("epoch")) is int and s["epoch"]==4 and s["record_sha256"]!=old["record_sha256"]
          and s.get("legacy_dispatcher_sha256")==old["legacy_dispatcher_sha256"]
          and s.get("legacy_receipt_sha256")==old["legacy_receipt_sha256"]
          and all(s.get(k)==v for k,v in candidate.items()),"new E4 writer or selector proof differs")
    identity=s.get("job_cohort")
    require(type(identity) is dict and set(identity)=={"repository","run_id","attempt","workflow_id","head_sha","job_ids"}
          and all(same(identity[k],scope[k]) for k in ("repository","run_id","attempt","head_sha"))
          and type(identity["workflow_id"]) is int and type(pins.workflow_id) is int
          and identity["workflow_id"]==pins.workflow_id and pins.workflow_id>0
          and same(identity["job_ids"],[bound["job_id"]]),"selector not strictly current single quality")
    expected_record={"version":2,"scope":"strix-ordinary-serial","epoch":4,
         "preserved":{key:v1[key] for key in PRESERVED},"candidate":candidate,
         "predecessor":{"receipt_sha256":sha(old_receipt),"dispatcher_sha256":old["legacy_dispatcher_sha256"],
                        "writer_policy_sha256":sha(old_policy)}}
    require(same(r,expected_record),"new E4 custody record differs from preserved v1 provenance")
    read=json_record(inspector)
    require(read.get("ready_for_review") is True and read.get("execution_authority") is False
         and read.get("current_attempt_first_quality_unassigned") is True
         and read.get("current_job")=="validation / quality"
         and read.get("protected_queue_or_claim_mutation") is False,"independent native observer did not qualify")
    rb=json_record(rollback)
    require(same(rb,{"generation":4,"kind":"exact-E4-stop-and-preserve-no-retry",
                    "previous_marker_sha256":pins.launch.spent_before_sha256,
                    "on_failure":"preserve-claim-selector-and-evidence;locally-reconcile-only",
                    "jobs":[bound["job_id"]],"write_prior_epoch":False,
                    "may_retry":False,"implicit_fallback":False}),"rollback cannot retry or mutate old epoch")
    return bound


@dataclass(frozen=True)
class NativeBundleReadback:
    """Fixed protected paths; authority and provenance are observed, never created."""
    pins: OutsideLaunch
    namespace_fd: int
    image_sha256: str
    generation: object
    maintenance: object

    def __call__(self):
        p=self.pins
        root=str(CODE_ROOT.parent/"core-successor-epoch4")
        require(os.geteuid()==0 and os.readlink(f"/proc/self/fd/{self.namespace_fd}")==root
               and sys.modules.get("runner_fleet.ordinary_generation") is self.generation
               and type(self.maintenance) is getattr(self.generation,"ImageMaintenance",None)
               and not self.maintenance.test_only and claim.pin(self.image_sha256),
               "not the separate protected native authority namespace")
        dev,ino=p.launch.namespace_identity
        node=issuer._check_dir(self.namespace_fd,uid=0,mode=0o700,device=dev)
        require(node.st_ino==ino,"wrong independently anchored authority inode")
        opts={"uid":0,"device":dev}
        approvals=issuer._open_dir(self.namespace_fd,"approvals",mode=0o500,**opts)
        try:
            escrow=issuer._open_dir(self.namespace_fd,"escrow",mode=0o700,**opts)
            try:
                def protected(fd,name):
                    return issuer._read_file(fd,name,immutable=True,**opts)
                approval=protected(approvals,"first-launch-approval.json")
                issued=protected(escrow,f"issued-{p.launch.next_job_id}.json")
                manifest=protected(approvals,"imports.json")
                activation_raw=protected(self.namespace_fd,"worker-activation.json")
                rollback=protected(approvals,"stop-policy.json")
                inspector=protected(approvals,"readiness-report.json")
            finally:
                os.close(escrow)
        finally:
            os.close(approvals)
        require(claim.pin(p.record_sha256),"wrong independently pinned record leaf")
        base=self.maintenance.lock_path.parent
        old=base/"dispatcher-transition-epoch3"
        fresh=base/"dispatcher-transition-epoch4"
        verify=self.generation._bundle_file
        with self.maintenance.locked(exclusive=False,participant="state"):
            selector=verify(self.maintenance,fresh/"selection.json",read=True)[1]
            row=verify(self.maintenance,fresh/("sha256-"+p.record_sha256+".json"),read=True)[1]
            writer=verify(self.maintenance,fresh/"writer-policy.json",read=True)[1]
            old_selector=verify(self.maintenance,old/"selection.json",read=True)[1]
            receipt_path=self.generation.paths(base,self.image_sha256)[2]
            receipt=verify(self.maintenance,receipt_path,read=True)[1]
            old_policy=claim.raw(self.maintenance.held_policy())
        return (approval,issued,manifest,activation_raw,selector,row,writer,old_selector,receipt,
                old_policy,rollback,inspector)


def invoke_once(namespace_fd, worker_fd, bundle_pins, observed_bundle, native_observers, *, clock):
    """Unregistered operator wrapper calls this only under distinct approved launch."""
    require(os.geteuid()==0 and type(observed_bundle) is NativeBundleReadback
          and observed_bundle.namespace_fd==namespace_fd and observed_bundle.pins is bundle_pins and callable(clock)
          and Path(os.readlink(f"/proc/self/fd/{worker_fd}"))==CODE_ROOT/"worker",
          "separately reviewed protected operator invocation required")
    # Import only already pinned observer bytes under the external wrapper.
    import root_observers
    controller_path=CODE_ROOT/"controller/root_observers.py"
    require(Path(root_observers.__file__).resolve(strict=True)==controller_path
          and type(native_observers) is root_observers.RootObservers
          and native_observers.anchors.owner==0
          and os.readlink(f"/proc/self/fd/{native_observers.anchors.claims_fd}")
             ==str(CODE_ROOT.parent/"core-successor-epoch4/claims"),
          "not the verified native root observer")
    for field,local in (("read_github","github"),("read_idle_and_capacity","idle_capacity"),
                        ("read_custody","custody"),("read_runner_absent","runner_absent")):
        fn=getattr(native_observers,field)
        require(getattr(fn,"__qualname__",None)=="bind_native.<locals>."+local
              and Path(fn.__code__.co_filename).resolve(strict=True)==controller_path,
              "stand-in observer is not an independently verified native binding")
    pins=bundle_pins
    def validated():
        ready=validate_installed(pins,*observed_bundle())
        require(same(native_observers.anchors.bound(),ready)
            and native_observers.anchors.expected.workflow_id==pins.workflow_id
            and ready["scope"]["image_sha256"]==observed_bundle.image_sha256,
            "observer independently bound to a different job")
        return ready
    validated()
    def queue():
        validated()
        return native_observers.queue()
    return launcher.run_reviewed_first_quality(namespace_fd,worker_fd,pins.launch,queue,
                                              native_observers.terminal,epoch_clock=clock,
                                              worker_provider_pins=pins.activation)
