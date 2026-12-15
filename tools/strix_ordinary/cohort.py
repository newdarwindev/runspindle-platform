"""Exact workflow rosters and eligibility for serial pickup."""

import time
from tools.runner_fleet.github_jobs import inventory, observe_push, positive
from tools.runner_fleet.direct_routing import queued_jobs
from . import submission as pr
from . import proof
from .release import require, OWNER

AGGREGATE = "strix-linux-x64"
AUTH = {f"auth_{i}" for i in range(1, 6)}
PARTITIONS = {"quality", "rust", "component", *(f"mutation_{i}" for i in range(1, 5))}
CORE = "newdarwindev/runspindle-core"
LIVE = ("queued", "in_progress", "pending")
FINAL = ("completed",)


def names(jobs, run, attempt, head, graph):
    require(len(set(graph)) == len(graph) and AGGREGATE in graph, "invalid signed roster")
    by_name = {}
    for job in jobs:
        name = job["name"].removeprefix("validation / ")
        require(
            name in graph
            and job["name"] == "validation / " + name
            and name not in by_name
            and positive(job["id"])
            and job["run_id"] == run
            and job["run_attempt"] == attempt
            and job["head_sha"] == head
            and job["labels"] == [f"runspindle-strix-direct-{run}-{attempt}-{name}"],
            "unexpected graph identity, alias or label",
        )
        by_name[name] = job
    require(len({row["id"] for row in jobs}) == len(jobs), "duplicate job identity")
    return by_name


def candidates(graph, roster, *, finish_failed=False, peers=None):
    """Only pick ready jobs after reconciling every predecessor with teardown."""
    required = set(graph)
    if AUTH.intersection(required):
        require(required == PARTITIONS | AUTH | {AGGREGATE}, "incomplete Core graph")
    initial = required - {AGGREGATE}
    if AUTH <= required:
        initial.remove("mutation_2")
    require(initial <= set(roster) <= required, "hold for complete workflow roots")
    done = set()
    failed = set()
    ready = set()
    for name, job in roster.items():
        if job["status"] == "completed":
            if job["conclusion"] != "success":
                # Only a real failed assignment or GitHub's dependency skip
                # can be terminal during a failed run. None count as passing.
                skipped = (
                    name == "mutation_2"
                    and AUTH <= required
                    and job["conclusion"] == "skipped"
                    and not job.get("runner_id")
                    and not job.get("runner_name")
                )
                assigned = (
                    job["conclusion"] in ("failure", "timed_out", "cancelled")
                    and positive(job.get("runner_id"))
                    and bool(job.get("runner_name"))
                )
                require(finish_failed and (assigned or skipped), "predecessor did not pass " + name)
                failed.add(name)
            done.add(name)
        elif job["status"] == "in_progress" and peers and job["id"] in peers:
            peer = peers[job["id"]]
            require(
                job["runner_id"] == peer["details"]["runner_id"] > 0
                and job["runner_name"] == peer["runner_name"] == "runspindle-fleet-" + peer["id"]
                and job["labels"] == [peer["details"]["serial_claim"]["label"]]
                and not job["conclusion"],
                "different active assignment",
            )
        elif job["status"] == "queued":
            require(
                job.get("runner_id") in (0, None)
                and not job.get("runner_name")
                and job["conclusion"] is None,
                "job already assigned",
            )
            ready.add(name)
        else:
            require(
                job["status"] in ("waiting", "pending", "requested")
                and not job.get("runner_id")
                and not job.get("runner_name"),
                "unresolved live assignment",
            )
    if AUTH <= required:
        if not AUTH <= done:
            require("mutation_2" not in done, "mutation_2 preceded auth")
            ready.discard("mutation_2")
        elif failed & AUTH:
            require(
                "mutation_2" not in roster
                or (
                    roster["mutation_2"]["status"] == "completed"
                    and roster["mutation_2"]["conclusion"] == "skipped"
                ),
                "failed auth cannot authorize mutation_2",
            )
        elif "mutation_2" in failed:
            require(roster["mutation_2"]["conclusion"] != "skipped", "unexplained dependency skip")
    if not (required - {AGGREGATE}) <= done:
        require(AGGREGATE not in done, "aggregate preceded partitions")
        ready.discard(AGGREGATE)
    return [roster[name] for name in graph if name in ready]


def core_source(api, route, config):
    require(route.repository == CORE and route.workflow_id == config["workflow_id"], "unexpected Core route")
    for branch in ("main", config["branch"]):
        require(pr.get_ref(api, route, branch) == config["head"], "Core source changed")
    pr.trusted(api, route, config["head"])
    blob = pr.workflow(api, route, config["head"], config["workflows"])
    require(blob == config["workflow"], "Core workflow changed")


def core_preflight(api, route, config, rejection):
    """Authenticated read-only comparison. A successful return has no rerun effect."""
    run_id = config["run"]
    path = f"/repos/{route.repository}/actions/runs/{run_id}"
    core_source(api, route, config)
    run = api("GET", path)
    validate_predecessor(run, config)
    prior = observe_push(api, route, run_id, statuses=FINAL, actor_ids={OWNER})
    require(
        prior.attempt == 1 and prior.sha == config["head"] and prior.workflow_blob == config["workflow"],
        "wrong predecessor",
    )
    fixed = api("GET", path + "/attempts/1")
    validate_predecessor(fixed, config)
    roster = names(
        inventory(api, path + "/attempts/1/jobs", "jobs"),
        run_id,
        1,
        config["head"],
        AUTH | PARTITIONS | {AGGREGATE},
    )
    require(set(roster) == AUTH | PARTITIONS | {AGGREGATE}, "historical roster incomplete")
    for name, job in roster.items():
        expected = config["previous"][name]
        require(
            job["status"] == "completed" and all(job[k] == v for k, v in expected.items()),
            "predecessor evidence changed " + name,
        )
    try:
        api("GET", path + "/attempts/2")
    except rejection as error:
        require(error.status == 404, "next attempt unknown")
    else:
        raise ValueError("a new attempt already exists")
    require(not inventory(api, f"/repos/{route.repository}/actions/runners", "runners"), "runner remains")
    validate_predecessor(api("GET", path), config)
    return {"predecessor": run_id, "attempt": 1, "status": "cancelled", "jobs": len(roster)}


def validate_predecessor(run, config):
    require(
        run["id"] == config["run"]
        and run["run_attempt"] == 1
        and run["status"] == "completed"
        and run["conclusion"] == "cancelled"
        and run["event"] == "push"
        and run["head_sha"] == config["head"]
        and run["head_branch"] == config["branch"]
        and run["workflow_id"] == config["workflow_id"]
        and run["path"] == ".github/workflows/validation.yml"
        and run["actor"]["id"] == run["triggering_actor"]["id"] == OWNER,
        "predecessor mismatch",
    )


def source(api, route, run, blob, package):
    """Do not treat the actor on a newly created mirror as the PR's authority."""
    branch, head = run["head_branch"], run["head_sha"]
    require(pr.get_ref(api, route, branch) == head, "run ref no longer points at head")
    if route.repository == CORE and run["id"] == package["core"]["run"]:
        spec = package["core"]
        require(
            run["run_attempt"] == spec["attempt"]
            and branch == spec["branch"]
            and head == spec["head"]
            and blob == spec["workflow"]
            and time.time() < spec["expires"],
            "outside approved Core qualification attempt",
        )
        core_source(api, route, spec)
        return
    cfg = package["repos"].get(route.repository)
    if cfg is None or cfg["workflow_id"] != route.workflow_id:
        return
    require(blob == pr.workflow(api, route, head, cfg["workflows"]), "workflow pin differs")
    if branch == "main":
        pr.trusted(api, route, head)
        return
    mirror = pr.REF.fullmatch(branch)
    if mirror:
        number = int(mirror[1])
        intent = pr.intent_for(route, head)
        require(
            mirror[2] == head
            and run["run_attempt"] == 1
            and intent
            and intent["branch"] == branch
            and intent["number"] == number
            and intent["workflow"] == blob,
            "no matching publication intent",
        )
        base, row = pr.current(api, route, number, head, cfg, running=run["id"])
        require(
            row["headRefName"] == intent["source"]
            and base == intent["base"]
            and row["autoMergeRequest"] == intent["auto"],
            "submission changed",
        )
    else:
        # An original ci/* push needs a current, owner-authored PR for its own source.
        base, prs = pr.rows(route)
        (row,) = [p for p in prs if p["headRefName"] == branch and p["headRefOid"] == head]
        require(pr.eligible(route, row, base, running=run["id"]), "source PR is stale or unauthorized")
        pr.trusted(api, route, base)


def validation(api, route, run_id, package, *, terminal=False, peers=None):
    pre = f"/repos/{route.repository}/actions/runs/{run_id}"
    statuses = FINAL if terminal else LIVE
    current = observe_push(api, route, run_id, statuses=statuses, actor_ids={OWNER})
    run = api("GET", pre)
    require(
        run["id"] == run_id
        and run["workflow_id"] == route.workflow_id
        and run["event"] == "push"
        and run["actor"]["id"] == run["triggering_actor"]["id"] == OWNER
        and run["run_attempt"] == current.attempt
        and run["head_sha"] == current.sha
        and run["status"] in statuses,
        "run changed during eligibility",
    )
    cfg = package["repos"][route.repository]
    graph = cfg["workflows"][current.workflow_blob]["jobs"]
    if terminal:
        require(
            run["conclusion"] == "success" and run["workflow_id"] == route.workflow_id,
            "workflow did not pass",
        )
    else:
        source(api, route, run, current.workflow_blob, package)
    jobs = inventory(api, f"{pre}/attempts/{current.attempt}/jobs", "jobs")
    roster = names(jobs, run_id, current.attempt, current.sha, graph)
    ready = candidates(graph, roster, finish_failed=not terminal, peers=peers)
    if terminal:
        require(
            not ready and set(roster) == set(graph) and all(r["conclusion"] == "success" for r in jobs),
            "terminal roster incomplete",
        )
    return current, ready, roster


def live_job(api, route, job, workflow, package, *, peers=None):
    config = package["repos"].get(route.repository)
    if config and route.workflow_id == config["workflow_id"]:
        current, ready, _ = validation(api, route, job["run_id"], package, peers=peers)
        if peers is not None:
            require("pool" in package, "pool worker has no selected release")
            ready = [j for j in ready if j["id"] == job["id"]]
        require(
            current.workflow_blob == workflow
            and current.attempt == job["run_attempt"]
            and current.sha == job["head_sha"]
            and ready
            and all(ready[0][k] == job[k] for k in ("id", "labels", "name")),
            "job no longer first eligible in exact roster",
        )
        return
    current, queued = queued_jobs(api, route, job["run_id"], actor_ids={OWNER})
    require(
        current.workflow_blob == workflow
        and current.sha == job["head_sha"]
        and current.attempt == job["run_attempt"]
        and any(
            j["id"] == job["id"] and j["labels"] == job["labels"] and j["name"] == job["name"] for j in queued
        ),
        "exact job no longer available",
    )
    run = api("GET", f"/repos/{route.repository}/actions/runs/{job['run_id']}")
    require(
        run["id"] == job["run_id"]
        and run["run_attempt"] == current.attempt
        and run["head_sha"] == current.sha
        and run["status"] in LIVE,
        "stale run",
    )
    source(api, route, run, workflow, package)


def terminal_check(api, route, aggregate):
    check = api("GET", f"/repos/{route.repository}/check-runs/{aggregate['id']}")
    require(
        check["id"] == aggregate["id"]
        and check["name"] == pr.CONTEXT
        and check["app"]["id"] == pr.APP
        and check["head_sha"] == aggregate["head_sha"]
        and check["conclusion"] == "success"
        and check["status"] == "completed"
        and check["details_url"] == aggregate["html_url"],
        "missing exact GitHub Actions aggregate",
    )


def reconcile(api, route, run_id, package, *, terminal=False, stream=None):
    current, ready, roster = validation(api, route, run_id, package, terminal=terminal)
    registered = inventory(api, f"/repos/{route.repository}/actions/runners", "runners")
    if stream is None:
        require(not registered, "a repository runner remains")
    else:
        owners = stream.others(route, run_id)
        require(all((r["name"], r["id"]) in owners for r in registered), "unknown repository runner")
    order = proof.pool_order if "pool" in package else proof.serial_order
    done = order(
        [
            proof.teardown(
                route, j, current.workflow_blob, package["pins"], package=package, allow_failure=not terminal
            )
            for j in roster.values()
            if j["status"] == "completed" and j["conclusion"] != "skipped"
        ]
    )
    if terminal:
        terminal_check(api, route, roster[AGGREGATE])
    return current, ready, done
