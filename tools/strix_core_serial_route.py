"""Finite normal-watcher Core lane, not an installed service or a trigger.

The canonical old watcher stays the discovery owner. One scoped exclusion
prevents the spent one-shot auth_2 from starving older eligible jobs. The
authority for a serial child must be a separately reviewed nine-job epoch,
not the original single attempt or an unbounded queue scan.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

from tools import strix_core_custody_launcher as startup, strix_pilot as worker

REPOSITORY = "newdarwindev/runspindle-core"
REPOSITORY_ID = 1456479093
WORKFLOW = 417698608
WORKFLOW_BLOB = "744358f5cf2653f7bb39d38323b9331271967e7d"
RUN, ATTEMPT = 48514187992, 1
HEAD = "8fd353625fb7724ae0aadd4b6ff16a36b4b3c898"
BRANCH = "ci/core-a5-shared-lock-qualification-20261210"
SPENT_JOB = 149039841933
SPENT_CLAIM_SHA = "271b181d96bd1d116284e5b9fb24f518d53643ee5904bd19c7460d3ee38e020d"
SPENT_PLAN_SHA = "8bd371ee1a1a0508b49f8d49640e42a0d7a106b9e6c88c63699f341af1de3dd1"
ONE_SHOT_CLAIM = Path("/opt/runspindle-fleet/core-auth2-one-job/attempt-consumed.json")
GUARD = {"max_parallel": 1, "memory_limit_bytes": 7 * 1024**3, "runtime_max_seconds": 25 * 60}
JOBS = {
    149039842000: "validation / mutation_4",
    149039842011: "validation / quality",
    149039842016: "validation / mutation_1",
    149039842049: "validation / mutation_3",
    149039842055: "validation / auth_1",
    149039842096: "validation / auth_3",
    149039842208: "validation / auth_5",
    149039842249: "validation / auth_4",
    149039842276: "validation / rust",
}
COHORT = dict(repository=REPOSITORY, workflow_id=WORKFLOW, run_id=RUN,
              attempt=ATTEMPT, head_sha=HEAD, job_ids=sorted(JOBS))


class Refused(ValueError):
    pass


def require(value, reason):
    if not value:
        raise Refused(reason)


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


@dataclass(frozen=True)
class Selection:
    mode: str
    item: tuple[int,int,int] | None


def spent_scope(raw):
    require(sha256(raw).hexdigest() == SPENT_CLAIM_SHA, "spent claim digest differs")
    row = json.loads(raw)
    scope = row.get("scope") or {}
    expected = {k: v for k, v in COHORT.items() if k != "job_ids"}
    expected.update(job_id=SPENT_JOB, name="validation / auth_2", workflow_blob=WORKFLOW_BLOB,
                    head_branch=BRANCH)
    require(canonical(scope) == canonical(expected) and row.get("approval_sha256") == SPENT_PLAN_SHA,
            "spent claim is outside this run/attempt/workflow/head")
    return True


def scoped_route(route):
    return (route.repository, route.repository_id, route.workflow_id) == (REPOSITORY,REPOSITORY_ID,WORKFLOW)


def verified_cohort(run, workflow_blob, rows):
    identity = {"id": RUN, "run_attempt": ATTEMPT, "head_sha": HEAD, "head_branch": BRANCH,
                "workflow_id": WORKFLOW, "event": "push"}
    require(workflow_blob == WORKFLOW_BLOB and
            all(canonical(run.get(k)) == canonical(v) for k,v in identity.items()), "exact workflow run differs")
    queued = {}
    for row in rows:
        if row.get("status") != "queued":
            continue
        jid = row.get("id")
        name = "validation / auth_2" if jid == SPENT_JOB else JOBS.get(jid)
        require(name is not None and row.get("name") == name and jid not in queued and not row.get("runner_id")
                and not row.get("runner_name") and row.get("run_attempt") == ATTEMPT
                and row.get("head_sha") == HEAD and row.get("run_id") in (None, RUN), "unexpected queued job")
        queued[jid] = row
    return queued


def review_packet(run, workflow_blob, rows, claim_raw, *, watcher_sha, worker_sha,
                  bootstrap_sha, epoch, legacy_receipt_sha, host_guard):
    """Produce inert canonical review bytes; does not confer active authority."""
    queued = verified_cohort(run,workflow_blob,rows)
    spent_scope(claim_raw)
    require(set(queued)=={SPENT_JOB,*JOBS},"initial nine-job manifest no longer matches live queue")
    require(type(epoch) is int and epoch >= 2,"successor requires a distinct additive epoch")
    require(canonical(host_guard)==canonical(GUARD),"host capacity guard differs")
    pins = {"watcher_sha256":watcher_sha,"worker_sha256":worker_sha,"bootstrap_sha256":bootstrap_sha,
            "legacy_receipt_sha256":legacy_receipt_sha}
    require(all(type(v) is str and len(v)==64 and all(c in "0123456789abcdef" for c in v)
                for v in pins.values()),"review pins missing")
    return canonical({"version":2,"scope":"ordinary-core-serial-successor","epoch":epoch,
        "cohort":COHORT,"job_names":JOBS,"defer_job_id":SPENT_JOB,"spent_claim_sha256":SPENT_CLAIM_SHA,
        "workflow_blob":WORKFLOW_BLOB,"host_guard":GUARD,**pins})


def pick_existing(next_queued, routes, cursor, *, run, workflow_blob, rows, claim_raw, exclude=()):
    """Pass through ordinary decisions but give a named bounded Core epoch no implicit fallback."""
    indexes = [i for i,r in enumerate(routes) if scoped_route(r)]
    if not indexes:
        return Selection("legacy",next_queued(routes,cursor,exclude=exclude))
    require(len(indexes)==1,"ambiguous approved Core route")
    idx=indexes[0]
    route=routes[idx]
    require(WORKFLOW_BLOB in (route.workflow_blob,*route.additional_workflow_blobs),"approved workflow blob removed")
    queued=verified_cohort(run,workflow_blob,rows)
    spent_scope(claim_raw)
    skipped=(idx,RUN,SPENT_JOB)
    choices=frozenset(exclude)|{skipped}
    item=next_queued(routes,cursor,exclude=choices)
    if item is None or item[0]!=idx:
        return Selection("legacy",item)
    require(item[1]==RUN and item[2] in JOBS and item[2] in queued and item not in choices,
            "no widening or fallback for scoped Core selection")
    return Selection("serial-core",item)


def prepare_child(reviewed_source, args, route, run, workflow_blob, rows, *, host_guard):
    """Run in existing reduced worker account before reserving; downstream gates stay independent."""
    require(scoped_route(route),"unrelated route may not open Core child")
    eligible=verified_cohort(run,workflow_blob,rows)
    require(args.job_id in JOBS and args.job_id in eligible and args.run_id==RUN, "job outside nine-job cohort")
    require(canonical(host_guard)==canonical(GUARD),"serial memory or lifetime guard differs")
    worker.require_serial_core_transition(args,route,smoke=None,expanded=False,prepared=False,compact=False)
    startup.prepare_worker_startup_imports(reviewed_source)
    return eligible[args.job_id]


def validate_boundary(api, route, selected, manifest, image_sha):
    """Actual Core split-name/eight-pin verifier on both policy observations."""
    require(scoped_route(route) and JOBS.get(selected["id"])==selected["name"], "exact job identity changed")
    before=worker.require_ordinary_validation_binding(api,route,selected,manifest,image_sha)
    after=worker.require_ordinary_validation_binding(api,route,selected,manifest,image_sha)
    require(before==after,"exact image policy changed before reservation")
    return before
