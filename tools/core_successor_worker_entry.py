"""Unregistered worker-side binding for exactly one different-generation Core quality job."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
from types import SimpleNamespace

from tools import core_successor_launcher as launcher
from tools import strix_core_one_job as v1_provenance
from tools import strix_core_serial_route as scope
from tools import strix_manager_claim as gate
from tools import strix_pilot as worker
from tools.runner_fleet.github_jobs import Route


class WorkerRefused(ValueError):
    """No admission or retry from an unreviewed worker request."""


def _need(ok, reason):
    if not ok:
        raise WorkerRefused(reason)


@dataclass(frozen=True)
class WorkerPins:
    """Supplied by a separately reviewed wrapper after closing all imports."""

    launch_approval_sha256: str
    new_escrow_sha256: str
    new_selector_sha256: str
    historical_selector_sha256: str
    new_custody_gate_sha256: str
    running_worker_sha256: str
    historical_canary_job_id: int
    historical_canary_runner_id: int
    baseline_component_job_id: int
    baseline_component_runner_id: int
    custody_path: Path
    custody_identity: tuple[int, ...]
    manager_path: Path
    manager_identity: tuple[int, ...]


def _bound_input(raw, pins):
    _need(type(pins) is WorkerPins and all(gate.pin(x) for x in (
        pins.launch_approval_sha256, pins.new_escrow_sha256, pins.new_selector_sha256,
        pins.historical_selector_sha256, pins.new_custody_gate_sha256, pins.running_worker_sha256,
    )) and pins.new_selector_sha256 != pins.historical_selector_sha256
        and all(type(x) is int and x > 0 for x in (
            pins.historical_canary_job_id, pins.historical_canary_runner_id,
            pins.baseline_component_job_id, pins.baseline_component_runner_id,
        )), "detached new worker or immutable predecessor pins invalid")
    for path, identity in ((pins.custody_path,pins.custody_identity),(pins.manager_path,pins.manager_identity)):
        _need(isinstance(path,Path) and path.is_absolute() and type(identity) is tuple
              and len(identity) == 5 and all(type(x) is int and x>=0 for x in identity),
              "exact operational lock pin missing")
    _need(pins.custody_identity[:2] != pins.manager_identity[:2], "operational locks alias")
    body = json.loads(raw)
    _need(type(body) is dict and set(body) == {"request_sha256","scope"} and gate.raw(body) == raw,
          "malformed inherited supervisor packet")
    bound = body["scope"]
    _need(type(bound) is dict and set(bound) == {
        "kind","generation","job_id","job_name","scope","escrow_sha256",
        "installed_manifest_sha256","interpreter_sha256","spent_before_sha256","guard",
    } and bound["kind"] == "external-core-successor-first-quality-launch"
       and type(bound["generation"]) is int and bound["generation"] == 4
       and bound["escrow_sha256"] == pins.new_escrow_sha256
       and all(gate.pin(bound[k]) for k in (
           "installed_manifest_sha256","interpreter_sha256","spent_before_sha256",
       )) and bound["job_name"] == "validation / quality",
          "no distinct quality-only launch packet")
    historical = scope.JOBS
    ordering=sorted(historical)
    args = {k: bound["scope"].get(k) for k in (
        "repository","run_id","attempt","head_sha","workflow_blob","image_sha256",
    )} if type(bound["scope"]) is dict else {}
    _need(len(ordering) == 9 and pins.historical_canary_job_id == ordering[0]
          and type(bound["job_id"]) is int and ordering[1] == bound["job_id"]
          and historical[bound["job_id"]] == bound["job_name"]
          and bound["job_id"] != scope.SPENT_JOB and pins.baseline_component_job_id not in historical
          and pins.baseline_component_job_id != scope.SPENT_JOB
          and gate.raw(args) == gate.raw(bound["scope"])
          and gate.raw(args) == gate.raw({
              "repository":scope.REPOSITORY,"run_id":scope.RUN,"attempt":scope.ATTEMPT,
              "head_sha":scope.HEAD,"workflow_blob":scope.WORKFLOW_BLOB,
              "image_sha256":args.get("image_sha256"),
          }) and gate.pin(args.get("image_sha256"))
          and gate.raw(bound["guard"]) == gate.raw(scope.GUARD), "scope, job, or guard differs")
    request = sha256(gate.raw({
        "action":"exact-first-quality-only", "approval":pins.launch_approval_sha256,
        "escrow":pins.new_escrow_sha256, "scope":bound,
    })).hexdigest()
    _need(body["request_sha256"] == request, "root/worker job challenge differs")
    return bound, request


def verify_unassigned_prefix(bound,pins,run,blob,rows,queued_inventory):
    """Existing exact cohort verification plus exact terminal predecessor readbacks."""
    queued = scope.verified_cohort(run,blob,rows)
    expected_queue = (set(scope.JOBS)-{pins.historical_canary_job_id}) | {scope.SPENT_JOB}
    _need(set(queued) == expected_queue and bound["job_id"] in queued,
          "current GitHub queue differs; no fallback")
    _need(type(queued_inventory) in (list,tuple)
          and set(r["id"] for r in queued_inventory) == expected_queue
          and len(queued_inventory) == len(expected_queue), "independent admission inventory differs")
    all_rows={r["id"]:r for r in rows}
    _need(len(all_rows)==len(rows) and set(all_rows)==expected_queue | {
        pins.baseline_component_job_id,pins.historical_canary_job_id,
    }, "complete exact attempt roster is not established")
    for job,name,runner in (
        (pins.baseline_component_job_id,"validation / component",pins.baseline_component_runner_id),
        (pins.historical_canary_job_id,scope.JOBS[pins.historical_canary_job_id],pins.historical_canary_runner_id),
    ):
        expected={"name":name,"conclusion":"success","status":"completed","runner_id":runner,
                  "run_id":scope.RUN,"run_attempt":scope.ATTEMPT,"head_sha":scope.HEAD}
        _need(all(gate.raw(all_rows[job].get(k)) == gate.raw(v) for k,v in expected.items()),
              "completed predecessor no longer matches scoped runner")
    return queued[bound["job_id"]]


def _observation(route,bound,pins):
    prefix=f"/repos/{scope.REPOSITORY}/actions/runs/{scope.RUN}"
    run=worker.api("GET",prefix)
    attempt,inventory=worker.queued_jobs(worker.api,route,scope.RUN,actor_ids={worker.OWNER})
    rows=worker.api("GET",prefix+f"/attempts/{scope.ATTEMPT}/jobs?per_page=100")["jobs"]
    verify_unassigned_prefix(bound,pins,run,attempt.workflow_blob,rows,inventory)
    return run,attempt.workflow_blob,rows


def _check_capacity(fields):
    gib=1<<30
    floors={"available_memory":13*gib,"root_free":30*gib,"filesystem_free":46*gib+3*gib//4,
            "pool_free":46*gib+3*gib//4}
    _need(type(fields) is dict and all(type(fields.get(k)) is int and fields[k]>=v for k,v in floors.items())
          and type(fields.get("pool_metadata_percent")) in (float,int)
          and 0 <= fields["pool_metadata_percent"] < 80, "independent capacity no longer qualifies")


def _held_by_self(pins):
    observed=Path("/proc/locks").read_text()
    return all(tuple(gate.manager_identity(path)) == identity
               and launcher._kernel_holds_mode(os.getpid(),identity,mode,observed)
               for path,identity,mode in (
                   (pins.custody_path,pins.custody_identity,"READ"),
                   (pins.manager_path,pins.manager_identity,"WRITE"),
               ))


def _check_transition(transition,pins):
    runtime_module=worker.custody_gate_module(transition.gate)
    _need(type(getattr(runtime_module,"AUTHORITY_GENERATION",None)) is int
          and runtime_module.AUTHORITY_GENERATION == 4
          and transition.gate.expected_selector_sha256 == pins.new_selector_sha256
          and v1_provenance.digest(pins.new_custody_gate_sha256),
          "old E3 transition may be provenance only, not a live E4 gate")
    v1_provenance.read_pin(Path(runtime_module.__file__).resolve(strict=True),pins.new_custody_gate_sha256,immutable=True)
    v1_provenance.read_pin(Path(worker.__file__).resolve(strict=True),pins.running_worker_sha256,immutable=True)


def run_exact_first_quality(channel, raw_request, pins, installed_transition, observe_local_capacity):
    """No CLI, selection creation, or bootstrap fallback.

    A separately root-pinned packaging wrapper must authenticate and construct
    a genuine reviewed E4 transition object and bind a local observer that reads
    current storage/capacity. Historical E3 content only supplies provenance.
    """
    _need(os.geteuid()!=0 and callable(observe_local_capacity), "scope is the reduced worker only")
    v1_provenance.require_root_channel(os.dup(channel.fileno()))
    bound,request=_bound_input(raw_request,pins)
    _check_transition(installed_transition,pins)
    route=Route(scope.REPOSITORY,scope.REPOSITORY_ID,scope.WORKFLOW,scope.WORKFLOW_BLOB)
    args=SimpleNamespace(lane="direct",route=route,run_id=scope.RUN,job_id=bound["job_id"])
    run,blob,rows=_observation(route,bound,pins)
    scope.prepare_child(v1_provenance.read_pin,args,route,run,blob,rows,host_guard=scope.GUARD)
    _check_capacity(observe_local_capacity())
    acknowledged=False

    def locked_before_admission():
        nonlocal acknowledged
        _need(not acknowledged and _held_by_self(pins),
              "worker has not acquired shared custody then exclusive manager; no ACK")
        # Existing worker called this inside State.lock, before reservation.
        _observation(route,bound,pins)
        _check_capacity(observe_local_capacity())
        _need(_held_by_self(pins), "worker lost its shared/exclusive locks before root ACK")
        claim=gate.check_before_admission(channel,request)
        _need(gate.pin(claim), "missing durable claim ACK")
        installed_transition.gate.accept_authenticated_ack(request,claim)
        acknowledged=True

    outcome=worker.run(args,core_transition=installed_transition,serial_claim_gate=locked_before_admission)
    _need(acknowledged, "reviewed worker did not invoke before-admission claim callback")
    return outcome


def run_private_handoff_first_quality(channel, authority_fd, raw_request, pins, provider, maintenance,
                                     immutable_selector_readback, observe_local_capacity):
    """Call only from the separately sealed and closed reduced-worker entrypoint."""
    from tools import core_successor_provider_binding as binding
    bound,request=_bound_input(raw_request,pins)
    transition=binding.bind_worker_handoff(
        channel,authority_fd,request,provider,maintenance,immutable_selector_readback,
    )
    _need(transition.gate.approved_job_id==bound["job_id"]
          and transition.gate.launch_approval_sha256==pins.launch_approval_sha256,
          "private activation and exact worker request differ")
    return run_exact_first_quality(channel,raw_request,pins,transition,observe_local_capacity)
