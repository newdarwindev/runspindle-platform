"""Pick complete independent sets in dependency order. Prove concurrency before raising it."""

from datetime import datetime
from itertools import combinations
import json
from pathlib import Path
import uuid

from tools import strix_pilot as pilot
from . import release as rel, proof
from .release import sha, canonical, require
from .pool_transition import (
    authorized,
    CORE_BUILD_MIB,
    CORE_RUST_MIB,
    CORE_RUST_DISK_GIB,
    SMALL_MIB,
    COMPACT_MIB,
    BUILD_MIB,
)
from .witness import STORE, check_stop


def bound_serial(state, package):
    """The sole admission into the first capacity trial is the full serial Core proof."""
    require(authorized(package), "pool config missing")
    name = "newdarwindev/runspindle-core"
    spec = package["core"]
    repo = package["repos"][name]
    key = f"strix-qualified:strix-v1:{repo['repository_id']}:{spec['run']}:{spec['attempt']}:{spec['head']}"
    result = state.get(key)
    require(
        result
        and result["repo"] == name
        and result["head"] == spec["head"]
        and result["attempt"] == spec["attempt"]
        and result["run"] == spec["run"]
        and result["workflow"] == spec["workflow"]
        and len(result["jobs"]) == 13
        and result["jobs"][-1]["name"] == "validation / strix-linux-x64",
        "serialized qualification missing",
    )
    require(proof.serial_order(result["jobs"]) == result["jobs"], "unexpected ordering")
    require(sha(canonical([result])) == package["pool"]["qualified"], "qualified cohort changed")
    return [result]


def authorized_trial(coordinator, route, jobs):
    if not coordinator.core_done:
        return False
    if coordinator.tether_done:
        return True
    spec = coordinator.package["tether"]
    return (
        bool(jobs)
        and route.repository == spec["repo"]
        and pilot.is_shared_validation_route(route)
        and all(
            j["head_sha"] == spec["head"]
            and j["run_attempt"] == 1
            and j["name"]
            in ("validation / quality", "validation / component", "validation / strix-linux-x64")
            for j in jobs
        )
    )


def key(digest, slots):
    return f"strix-pool:verified:{digest}:{slots}"


def fits_trial(route, cfg, n):
    """Prefer enough independent measured jobs within a dependency tier."""
    if n not in (2, 3, 4):
        return False
    for blob, contract in cfg["workflows"].items():
        sizes = [
            pilot.mixed_job_memory(route, {"name": "validation / " + name}, blob)
            for name in contract["jobs"]
            if name not in ("mutation_2" if "auth_1" in contract["jobs"] else None, "strix-linux-x64")
        ]
        if sum(x <= pilot.MIXED_MEMORY_LIMIT for x in sizes) >= n:
            return True
    return False


def overlap(records, n, digest):
    """All independent observers and GitHub must agree on simultaneous operation."""
    records = proof.pool_order(records)
    require(
        n in (2, 3, 4)
        and len(records) == n
        and {r["slot"] for r in records} == set(range(n))
        and len({r["wave"] for r in records}) == 1
        and len({r["boot"] for r in records}) == 1
        and len({r["run"] for r in records}) == len({r["attempt"] for r in records}) == 1
        and all(
            r["release"] == digest
            and r["conclusion"] == "success"
            and type(r["peak"]) is int
            and 0 < r["peak"] < r["limit"]
            for r in records
        ),
        "unverified trial",
    )
    seconds = (
        min(datetime.fromisoformat(r["finished_at"]) for r in records)
        - max(datetime.fromisoformat(r["assigned_at"]) for r in records)
    ).total_seconds()
    vm_us = min(r["stop_us"] for r in records) - max(r["start_us"] for r in records)
    require(seconds > 0 and vm_us > 0, "no concurrent execution")
    return dict(slots=n, release=digest, job_seconds=seconds, vm_us=vm_us, jobs=records)


def confirm(state, report, level, digest):
    require(canonical(overlap(report["jobs"], level, digest)) == canonical(report), "capacity report differs")
    for result in report["jobs"]:
        (row,) = state.db.execute("SELECT * FROM resources WHERE id=?", (result["resource"],)).fetchall()
        d = json.loads(row["details"])
        a, b = (rel.parse(rel.read(STORE / (row["id"] + f".{phase}.json"))) for phase in ("start", "stop"))
        check_stop(a, b, b["events"])
        remote = d["pilot_result"]["job"]
        require(
            a == d["pilot_result"]["vm_start"]
            and b == d["pilot_result"]["vm_stop"]
            and a["invocation"] == b["invocation"] == result["invocation"]
            and a["job"] == remote["id"] == row["requested_job"] == result["job"]
            and remote["runner_id"] == result["runner_id"]
            and remote["conclusion"] == "success"
            and remote["started_at"] == result["assigned_at"]
            and remote["completed_at"] == result["finished_at"]
            and row["phase"] == "destroyed"
            and a["slot"] == result["slot"] == row["slot"]
            and d["serial_claim"]["wave"] == result["wave"]
            and d["serial_claim"]["release"] == digest
            and a["monotonic_us"] == result["start_us"]
            and b["monotonic_us"] == result["stop_us"]
            and d["pilot_result"]["guest_memory_peak_bytes"] == result["peak"]
            and result["limit"] == d["memory_limit_bytes"]
            and proof.cleanup_verified(dict(row) | dict(details=d))
            and d["image_reference_v1"]["state"] == "released"
            and d["retention_custody_verified"] is True
            and d["guest_payload_disposal_complete"] is True,
            "trial evidence changed",
        )


def ceiling(state, package):
    bound_serial(state, package)
    prior = package["pool"].get("refill")
    if prior is not None:
        digest = prior["release"]
        reports = [state.get(key(digest, level)) for level in range(2, 5)]
        require(
            digest != sha(canonical(package)) and all(reports) and sha(canonical(reports)) == prior["trials"],
            "unproven capacity carryover",
        )
        for level, report in enumerate(reports, 2):
            confirm(state, report, level, digest)
        return 4
    digest = sha(canonical(package))
    for level in range(2, 5):
        report = state.get(key(digest, level))
        if report is None:
            return level
        confirm(state, report, level, digest)
    return 4


def advance(state, package, records, log):
    if package["pool"].get("refill") is not None:
        return
    digest = sha(canonical(package))
    n = len(records)
    if n < 2 or state.get(key(digest, n)) is not None:
        return
    with state.lock(), state.transaction():
        require(not state.active(), "unreleased claim during capacity trial")
        if n != ceiling(state, package):
            return
        try:
            report = overlap(records, n, digest)
        except (TypeError, KeyError, ValueError):
            log("trial_held", slots=n)
            return
        confirm(state, report, n, digest)
        state.db.execute("INSERT INTO control VALUES(?,?)", (key(digest, n), canonical(report).decode()))
    log(
        "trial_passed",
        slots=n,
        seconds=report["job_seconds"],
        jobs=[r["job"] for r in records],
        peaks=[r["peak"] for r in records],
        next=min(4, n + 1),
    )


def pressure():
    def metric(path, kind):
        (row,) = [
            s for s in Path("/proc/pressure", path).read_text().splitlines() if s.startswith(kind + " ")
        ]
        return float(dict(p.split("=") for p in row.split()[1:])["avg10"])

    if metric("memory", "some") >= 1 or metric("memory", "full") >= 0.5 or metric("io", "full") >= 20:
        raise pilot.CapacityUnavailable("host under pressure")


SMALL_LIMIT = SMALL_MIB << 20
COMPACT_LIMIT = COMPACT_MIB << 20
BUILD_LIMIT = BUILD_MIB << 20
CORE_BUILD_LIMIT = CORE_BUILD_MIB << 20
CORE_RUST_LIMIT = CORE_RUST_MIB << 20
CORE_LIMITS = (CORE_BUILD_LIMIT, CORE_RUST_LIMIT)


def continuous_limit(route, job, workflow):
    """Only an exact measured workflow and job can use a reduced ceiling."""
    prior = pilot.mixed_job_memory(route, job, workflow)
    key = (route.repository, workflow)
    if prior == pilot.MIXED_SLIM_LIMIT:
        # The signed legacy sizing table above already checks the exact
        # repository, blob and job. Never infer a mutation profile by prefix.
        if job["name"] == "validation / strix-linux-x64" or (
            route.repository
            in (
                "newdarwindev/runspindle-refinery",
                "newdarwindev/runspindle-console",
                "newdarwindev/runspindle-platform",
            )
            and job["name"] in {f"validation / mutation_{n}" for n in (1, 2, 4)}
        ):
            return COMPACT_LIMIT
        return SMALL_LIMIT
    if prior == pilot.MIXED_MEDIUM_LIMIT and key in {
        ("newdarwindev/runspindle-host", "244fc947a89a5fe03e04bc1a761842647da24148"),
        ("newdarwindev/runspindle-platform", "a51298381a2e33978053017b4124b808c8921f7b"),
        ("newdarwindev/runspindle-platform", "8172c1ec7f9c028c8f1281d7756541a17982f911"),
        ("newdarwindev/runspindle-tether", "ad80e49b7eb14a02eb57bfc1e554b92f58c0203a"),
    }:
        return BUILD_LIMIT
    if (
        route.repository == "newdarwindev/runspindle-core"
        and workflow
        in ("744358f5cf2653f7bb39d38323b9331271967e7d", "df2d28230a3388c4b7e8e007f080551bfbfcd9cb")
        and prior == pilot.STANDARD_GUEST_MEMORY_LIMIT
        and job["name"]
        in {
            "validation / rust",
            *(f"validation / mutation_{i}" for i in range(1, 5)),
            *(f"validation / auth_{i}" for i in range(1, 6)),
        }
    ):
        return CORE_RUST_LIMIT if job["name"] == "validation / rust" else CORE_BUILD_LIMIT
    return prior


def require_budget(budget, limits, disk_extra, credit=0):
    gib = pilot.GIB
    n = len(limits)
    require(
        n in range(1, 5)
        and all(
            type(x) is int
            and x
            in (
                pilot.MIXED_MEDIUM_LIMIT,
                pilot.MIXED_MEMORY_LIMIT,
                pilot.MIXED_SLIM_LIMIT,
                pilot.STANDARD_GUEST_MEMORY_LIMIT,
                SMALL_LIMIT,
                COMPACT_LIMIT,
                BUILD_LIMIT,
                *CORE_LIMITS,
            )
            for x in limits
        )
        and 0 <= credit <= sum(limits)
        and disk_extra in (0, 24 * gib),
        "unknown budget",
    )
    disk = (25 * n + 24) * gib + n * disk_extra
    # The larger Platform reservation already covers every overlay at 48 GiB.
    if not disk_extra:
        disk += (
            limits.count(CORE_RUST_LIMIT) * (CORE_RUST_DISK_GIB - pilot.fleet_backend.GUEST_DISK_GIB) * gib
        )
    if (
        sum(limits) > pilot.MIXED_FLEET_MEMORY_LIMIT
        or budget["available_memory"] + credit < sum(limits) + pilot.PARALLEL_HOST_MEMORY_RESERVE
        or budget["root_free"] < pilot.ROOT_FREE_RESERVE
        or min(budget["pool_free"], budget["filesystem_free"]) < disk
        or not 0 <= budget["pool_metadata_percent"] < 80
    ):
        raise pilot.CapacityUnavailable("guest or host reserve would be consumed")
    return disk


def select(route, jobs, workflow, maximum, budget):
    require(type(maximum) is int and maximum in (1, 2, 3, 4), "invalid concurrency")
    ordinary = pilot.is_shared_validation_route(route)
    candidates = [
        (j, pilot.mixed_job_memory(route, j, workflow) if ordinary else pilot.STANDARD_GUEST_MEMORY_LIMIT)
        for j in jobs
    ]
    if not ordinary:
        maximum = 1
    for width in range(min(maximum, len(jobs)), 0, -1):
        for subset in combinations(candidates, width):
            # Keep the oldest ready job in every set so a large job cannot starve.
            if subset[0] != candidates[0]:
                continue
            ranked = sorted(subset, key=lambda item: -item[1])
            if width == 4 and ranked[-1][1] > pilot.MIXED_MEMORY_LIMIT:
                continue
            try:
                require_budget(budget, [m for j, m in ranked], pilot.guest_disk_plan(route)[1])
            except pilot.CapacityUnavailable:
                continue
            return ranked
    raise pilot.CapacityUnavailable("no safe job fits")


def plan(state, package, route, jobs, workflow):
    from tools.runner_fleet.storage_identity import storage_identity

    pressure()
    with state.lock():
        require(not state.active(), "outstanding claim")
        rel.live_snapshot(package, "idle")
        maximum = ceiling(state, package)
        budget = pilot.observe_capacity(rel.STATE, storage_identity)
        chosen = select(route, jobs, workflow, maximum, budget)
        wave = uuid.uuid4().hex
        require(
            len({j["id"] for j, m in chosen}) == len(chosen)
            and len({j["labels"][0] for j, m in chosen}) == len(chosen)
            and all(
                j["status"] == "queued"
                and not j.get("runner_id")
                and not j.get("runner_name")
                and all(j[k] == jobs[0][k] for k in ("run_id", "run_attempt", "head_sha"))
                for j, m in chosen
            ),
            "non-independent requests",
        )
        layout = [
            {"slot": s, "job": j["id"], "limit": m, "label": j["labels"][0], "name": j["name"]}
            for s, (j, m) in enumerate(chosen)
        ]
        return chosen, dict(wave=wave, layout=layout, maximum=maximum)
