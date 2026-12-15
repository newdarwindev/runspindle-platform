"""Single coordinator for independent ready jobs of one exact workflow attempt."""

import time

from tools import strix_pilot as pilot
from tools.runner_fleet.github_jobs import inventory
from . import release as rel, proof, pool_schedule as schedule
from .pool_admission import PoolAdmission, host
from .release import require


def execute(package, route, job, workflow, plan, slot, barrier, book=None):
    from .supervisor import launch, log

    guard = None
    try:
        guard = PoolAdmission(route, job, workflow, plan, slot, barrier, book)
        require(guard.package == package, "selected release changed")
        launch(route, job, package, guard)
    except Exception as exc:
        # The parent must independently check the ledger for both claims and
        # the resource before treating an unreserved job as deferred.
        if guard is not None and guard.reservation_id is None:
            log(
                "preflight_held",
                repo=route.repository,
                run=job["run_id"],
                job=job["id"],
                slot=slot,
                reason=type(exc).__name__,
            )
            if "refill" in plan:
                transient = isinstance(exc, (pilot.CapacityUnavailable, pilot.GitHubUnavailable))
                raise SystemExit(76 if transient else 75) from None
        raise
    finally:
        # A peer that fails before reaching registration must not strand an
        # independent job, even if that job has not reached the barrier yet.
        barrier.abort()


def wait(coordinator, children, log):
    while any(child.is_alive() for child in children):
        for child in children:
            child.join(2)
        if coordinator.stopping.is_set() or coordinator.inbox.next > time.monotonic():
            continue
        try:
            if not pilot.github_rate_limit_delay(0, reserve=750):
                coordinator.inbox.sample()
        except Exception as exc:
            log("inventory_deferred", reason=type(exc).__name__)


def verify_done(package, route, job, workflow, exitcode, plan, slot):
    require(exitcode in (0, 1), "unresolved worker")
    live = pilot.api("GET", f"/repos/{route.repository}/actions/jobs/{job['id']}")
    require(
        (live["conclusion"] == "success") == (exitcode == 0)
        and all(live[k] == job[k] for k in ("id", "labels", "name", "run_id", "run_attempt", "head_sha")),
        "worker and assignment disagree",
    )
    pins = package["pins"] if pilot.is_shared_validation_route(route) else None
    result = proof.teardown(route, live, workflow, pins, package=package, allow_failure=True)
    if "refill" in plan:
        (entry,) = [item for item in plan["layout"] if item["job"] == job["id"]]
    else:
        entry = plan["layout"][slot]
    require(
        result["slot"] == slot
        and result["wave"] == plan["wave"]
        and result["limit"] == entry["limit"]
        and entry["job"] == job["id"],
        "slot or wave receipt changed",
    )
    return result


def dispatch(coordinator, state, route, jobs, workflow, log, capacity):
    if coordinator.stopping.is_set():
        return
    package = coordinator.package
    capacity()
    host("verify-network")
    require(
        not inventory(pilot.api, f"/repos/{route.repository}/actions/runners", "runners"), "unexpected runner"
    )
    if package["pool"].get("refill") and coordinator.tether_done and pilot.is_shared_validation_route(route):
        if package["pool"].get("continuous"):
            from . import pool_stream

            if pool_stream.shareable(route, jobs[0]):
                return pool_stream.Stream(coordinator, state, log).run(route, jobs, workflow)
        from . import pool_refill

        return pool_refill.dispatch(coordinator, state, route, jobs, workflow, log)
    chosen, plan = schedule.plan(state, package, route, jobs, workflow)
    if pilot.github_rate_limit_delay(0, reserve=520 + 130 * len(chosen)):
        raise pilot.GitHubRateLimited("reserve per active worker")
    context = pilot.get_context("fork")
    barrier = context.Barrier(len(chosen))
    children = []
    log("wave", repo=route.repository, run=jobs[0]["run_id"], size=len(chosen), **plan)
    try:
        for slot, (job, limit) in enumerate(chosen):
            if coordinator.stopping.is_set():
                barrier.abort()
                break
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
            )
            child = context.Process(target=execute, args=(package, route, job, workflow, plan, slot, barrier))
            child.start()
            children.append(child)
        wait(coordinator, children, log)
    finally:
        for child in children:
            child.join()
    require(not state.active(), "unresolved guest or cleanup")
    rel.live_snapshot(package, "idle")
    require(
        not inventory(pilot.api, f"/repos/{route.repository}/actions/runners", "runners"),
        "registration remains",
    )
    records = []
    problem = None
    for slot, child in enumerate(children):
        job = chosen[slot][0]
        try:
            result = verify_done(package, route, job, workflow, child.exitcode, plan, slot)
            log("released", repo=route.repository, **result)
            records.append(result)
        except Exception as exc:
            log(
                "worker_held",
                repo=route.repository,
                job=job["id"],
                slot=slot,
                code=child.exitcode,
                reason=type(exc).__name__,
            )
            problem = exc
    if problem:
        raise problem
    if len(children) == len(chosen):
        schedule.advance(state, package, records, log)
