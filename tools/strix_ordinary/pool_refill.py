"""Bounded reuse of qualified slots for independent, freshly observed work.

Only one repository and one exact workflow revision participate. Each job in
the immutable group was runnable at selection. Adding a downstream job requires
a new group after readback of every predecessor and its cleanup.
"""

import uuid

from tools import strix_pilot as pilot
from tools.runner_fleet.github_jobs import SHA, positive
from . import pool_schedule as schedule, release as rel
from .release import require


def descriptor(job, limit):
    return dict(
        job=job["id"],
        name=job["name"],
        run=job["run_id"],
        attempt=job["run_attempt"],
        head=job["head_sha"],
        label=job["labels"][0],
        limit=limit,
    )


def contract(route, workflow, jobs):
    require(
        pilot.is_shared_validation_route(route)
        and workflow in (route.workflow_blob, *route.additional_workflow_blobs)
        and 1 <= len(jobs) <= 16,
        "only bounded ordinary work can refill slots",
    )
    for job in jobs:
        name = job["name"].removeprefix("validation / ")
        require(
            all(positive(job[k]) for k in ("id", "run_id", "run_attempt"))
            and type(job["head_sha"]) is str
            and SHA.fullmatch(job["head_sha"])
            and job["status"] == "queued"
            and job["conclusion"] is None
            and job.get("runner_id") in (None, 0)
            and not job.get("runner_name")
            and job["name"] == "validation / " + name
            and job["labels"] == [f"runspindle-strix-direct-{job['run_id']}-{job['run_attempt']}-{name}"],
            "assigned job or unexpected binding",
        )
    layout = [descriptor(j, pilot.mixed_job_memory(route, j, workflow)) for j in jobs]
    runs = {x["run"] for x in layout}
    require(
        1 <= len(runs) <= 4
        and len({(x["run"], x["attempt"], x["head"]) for x in layout}) == len(runs)
        and len({x["head"] for x in layout}) == len(runs)
        and len({x["label"] for x in layout}) == len({x["job"] for x in layout}) == len(layout),
        "duplicate or changed workflow member",
    )
    for run in runs:
        names = {x["name"] for x in layout if x["run"] == run}
        require("validation / strix-linux-x64" not in names or len(names) == 1, "dependent aggregate")
        require(
            "validation / mutation_2" not in names
            or not any(x.startswith("validation / auth_") for x in names),
            "mutation_2 must wait for auth",
        )
    return dict(
        wave=uuid.uuid4().hex,
        maximum=4,
        layout=layout,
        refill=dict(repository=route.repository, workflow_id=route.workflow_id, workflow=workflow),
    )


def permitted(slot, limit):
    return type(slot) is int and 0 <= slot < 4 and (slot < 3 or limit <= pilot.MIXED_MEMORY_LIMIT)


def member(guard):
    plan = guard.plan
    require(
        guard.ordinary
        and guard.package["pool"].get("refill")
        and type(plan["maximum"]) is int
        and plan["maximum"] == 4
        and guard.limit
        == (schedule.continuous_limit if "continuous" in plan else pilot.mixed_job_memory)(
            guard.route, guard.job, guard.workflow
        )
        and 1 <= len(plan["layout"]) <= 16
        and plan["refill"]
        == dict(
            repository=guard.route.repository, workflow_id=guard.route.workflow_id, workflow=guard.workflow
        )
        and plan["layout"].count(descriptor(guard.job, guard.limit)) == 1
        and permitted(guard.slot, guard.limit),
        "job outside authorized group",
    )


def peer(plan, scope):
    return plan["layout"].count(
        dict(
            job=scope["id"],
            name=scope["name"],
            run=scope["run_id"],
            attempt=scope["attempt"],
            head=scope["head_sha"],
            label=scope["label"],
            limit=scope["limit"],
        )
    ) == 1 and permitted(scope["slot"], scope["limit"])


def ready_order(route, jobs, workflow):
    """Keep the primary first, then start long jobs before filling from the queue."""
    first, *rest = jobs

    def priority(job):
        name = job["name"].removeprefix("validation / ")
        if name == "strix-linux-x64":
            return 0
        if (
            name == "component"
            or pilot.mixed_job_memory(route, job, workflow) == pilot.STANDARD_GUEST_MEMORY_LIMIT
        ):
            return 1
        return 2

    return [first, *sorted(rest, key=priority)]


def choose(route, workflow, waiting, occupied, budget, credit):
    """The locked worker repeats pricing with current physical measurements."""
    slots = set(range(4)) - set(occupied)
    for job in waiting:
        limit = pilot.mixed_job_memory(route, job, workflow)
        free = [s for s in sorted(slots) if permitted(s, limit)]
        if not free:
            continue
        try:
            schedule.require_budget(
                budget, [*occupied.values(), limit], pilot.guest_disk_plan(route)[1], credit
            )
        except pilot.CapacityUnavailable:
            continue
        # Slot three only accepts smaller profiles. Preserve flexible slots.
        return (3 if 3 in free else free[0]), job, limit
    return None


def preview(state, plan, children, route, workflow, waiting):
    from tools.runner_fleet.storage_identity import storage_identity
    from .pool_admission import memory

    schedule.pressure()
    occupied = {slot: fields[2] for slot, fields in children.items()}
    credit = 0
    for row in state.active():
        slot = row["slot"]
        d = row["details"]
        require(
            slot in occupied
            and row["requested_job"] == children[slot][1]["id"]
            and d["serial_claim"]["wave"] == plan["wave"]
            and d["memory_limit_bytes"] == occupied[slot],
            "unresolved resource during refill",
        )
        if (
            row["phase"] in ("cleaning", "uncertain")
            or (d.get("job_observation") or {}).get("status") == "completed"
        ):
            return None
        if row["phase"] in ("isolated", "registered"):
            try:
                credit += memory(slot, occupied[slot])
            except FileNotFoundError:
                # An exiting peer receives no credit. The worker will recheck
                # all current slot owners under the original admission locks.
                pass
    budget = pilot.observe_capacity(rel.STATE, storage_identity)
    return choose(route, workflow, waiting, occupied, budget, credit)


def unclaimed(state, route, job, slot):
    """A failed preflight can release no resource and cannot certify any work."""
    from .admission import claim_keys

    repo = route.repository.removeprefix("newdarwindev/")
    identity = dict(id=job["id"], run_id=job["run_id"], attempt=job["run_attempt"])
    return (
        not any(r["slot"] == slot for r in state.active())
        and not state.db.execute(
            "SELECT 1 FROM resources WHERE repository=? AND requested_job=? LIMIT 1", (repo, job["id"])
        ).fetchone()
        and all(state.get(k) is None for k in claim_keys(identity, job["name"], repo))
    )


def take_finished(
    children,
    package,
    route,
    workflow,
    plan,
    log,
    verify,
    *,
    state=None,
    held=None,
    waiting=None,
    retried=None,
):
    completed = []
    for slot, (process, job, limit) in list(children.items()):
        if process.is_alive():
            continue
        process.join()
        del children[slot]
        if (
            process.exitcode in (75, 76)
            and state is not None
            and held is not None
            and unclaimed(state, route, job, slot)
        ):
            # Only a transient read or capacity failure before any claim is
            # eligible for a single new preflight. Every worker re-reads the
            # source and GitHub assignment again under the normal guards.
            again = (
                process.exitcode == 76
                and waiting is not None
                and retried is not None
                and job["id"] not in retried
            )
            if again:
                retried.add(job["id"])
                waiting.append(job)
            else:
                held.append(job)
            log(
                "preflight_retry" if again else "deferred",
                repo=route.repository,
                run=job["run_id"],
                job=job["id"],
                slot=slot,
                reason="unclaimed",
            )
            continue
        try:
            result = verify(package, route, job, workflow, process.exitcode, plan, slot)
            require(
                result["release"] == rel.sha(rel.canonical(package)) and result["limit"] == limit,
                "unverified worker exit",
            )
            log("released", repo=route.repository, **result)
            completed.append(result)
        except Exception as exc:
            log(
                "worker_held",
                repo=route.repository,
                run=job["run_id"],
                job=job["id"],
                slot=slot,
                code=process.exitcode,
                reason=type(exc).__name__,
            )
            raise
    return completed


def dispatch(coordinator, state, route, jobs, workflow, log):
    from . import pool_group
    from .pool_dispatch import execute, verify_done, wait
    from tools.runner_fleet.github_jobs import inventory
    import time

    package = coordinator.package
    require(
        coordinator.core_done
        and coordinator.tether_done
        and package["pool"].get("refill")
        and pilot.is_shared_validation_route(route)
        and schedule.ceiling(state, package) == 4
        and not state.active(),
        "refill is not qualified",
    )
    entries = pool_group.gather(coordinator, state, route, jobs, workflow, log)
    plan = contract(route, workflow, entries)
    waiting = ready_order(route, entries, workflow)
    context = pilot.get_context("fork")
    children = {}
    completed = []
    held = []
    retried = set()
    log(
        "group",
        repo=route.repository,
        wave=plan["wave"],
        runs=sorted({j["run_id"] for j in entries}),
        size=len(entries),
    )
    try:
        while children or waiting:
            completed.extend(
                take_finished(
                    children,
                    package,
                    route,
                    workflow,
                    plan,
                    log,
                    verify_done,
                    state=state,
                    held=held,
                    waiting=waiting,
                    retried=retried,
                )
            )
            if coordinator.stopping.is_set():
                waiting.clear()
            if waiting and len(children) < 4:
                try:
                    selected = preview(state, plan, children, route, workflow, waiting)
                except pilot.CapacityUnavailable:
                    if not children:
                        raise
                    selected = None
                if selected:
                    if pilot.github_rate_limit_delay(0, reserve=520 + 130 * (len(children) + 1)):
                        raise pilot.GitHubRateLimited("reserve per active worker")
                    slot, job, limit = selected
                    require(slot not in children and permitted(slot, limit), "unavailable refill slot")
                    if coordinator.stopping.is_set():
                        continue
                    log(
                        "pickup",
                        repo=route.repository,
                        run=job["run_id"],
                        job=job["id"],
                        name=job["name"],
                        attempt=job["run_attempt"],
                        head=job["head_sha"],
                        slot=slot,
                        limit=limit,
                        wave=plan["wave"],
                    )
                    # The proof trials synchronized listener startup. After
                    # qualification each listener proceeds on its own admission.
                    process = context.Process(
                        target=execute, args=(package, route, job, workflow, plan, slot, context.Barrier(1))
                    )
                    process.start()
                    children[slot] = (process, job, limit)
                    waiting.remove(job)
                    continue
                if not children:
                    raise pilot.CapacityUnavailable("no eligible refill fits")
            for child, _, _ in children.values():
                child.join(1)
            if children and not coordinator.stopping.is_set() and coordinator.inbox.next <= time.monotonic():
                try:
                    if not pilot.github_rate_limit_delay(0, reserve=750):
                        coordinator.inbox.sample()
                except Exception as exc:
                    log("inventory_deferred", reason=type(exc).__name__)
    finally:
        wait(coordinator, [p for p, _, _ in children.values()], log)
        for process, _, _ in children.values():
            process.join()
    require(not state.active(), "unreleased group claim")
    rel.live_snapshot(package, "idle")
    require(
        not inventory(pilot.api, f"/repos/{route.repository}/actions/runners", "runners"),
        "group registration remains",
    )
    if not coordinator.stopping.is_set():
        require(
            len(completed) + len(held) == len(entries)
            and {r["job"] for r in completed} | {j["id"] for j in held} == {j["id"] for j in entries},
            "incomplete group proof",
        )
        for run_id in {j["run_id"] for j in held}:
            coordinator.refuse(route, run_id, pilot.CapacityUnavailable("unclaimed preflight"))
        pool_group.finish(coordinator, state, route, jobs[0]["run_id"], entries, log)
