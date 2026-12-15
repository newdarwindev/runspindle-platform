"""Plan a bounded set of non-merging PRs on the same base and exact revision."""

import time
from tools import strix_pilot as pilot
from . import cohort, submission as pr
from .release import require


def matches(intent, base, workflow):
    return bool(
        intent and intent["auto"] is None and intent["base"] == base and intent["workflow"] == workflow
    )


def participant(route, primary, run, workflow):
    return (
        run["status"] in cohort.LIVE
        and run["run_attempt"] == 1
        and run["event"] == "push"
        and run["head_sha"] != primary["head"]
        and matches(pr.intent_for(route, run["head_sha"]), primary["base"], workflow)
    )


def eligible_rows(coordinator, route, primary):
    now = time.monotonic()
    return sorted(
        (
            r
            for q, r in coordinator.inbox.heads
            if q == route
            and r["number"] != primary["number"]
            and not r["isDraft"]
            and r["headRefOid"] != primary["head"]
            and r["baseRefOid"] == primary["base"]
            and r["autoMergeRequest"] is None
            and coordinator.recheck.get((route.repository, r["number"], r["headRefOid"], r["baseRefOid"]), 0)
            <= now
        ),
        key=lambda row: row["number"],
    )


def runs(coordinator, state, route, jobs, workflow, log):
    """Group peers only after the primary PR was authorized by the normal scheduler."""
    first = jobs[0]
    primary = pr.intent_for(route, first["head_sha"])
    if not primary or not matches(primary, primary["base"], workflow):
        return []
    # Main, original ci/* and owner-enabled auto-merge continue individually.
    own = pilot.api("GET", f"/repos/{route.repository}/actions/runs/{first['run_id']}")
    if (
        own["head_branch"] != primary["branch"]
        or own["run_attempt"] != 1
        or own["head_sha"] != primary["head"]
    ):
        return []
    cfg = coordinator.package["repos"][route.repository]
    count = min(4, 16 // max(1, len(cfg["workflows"][workflow]["jobs"]) - 1))
    if count < 2:
        return []
    found = []
    index = coordinator.routes.index(route)
    # Recover a partially filled group after restart from durable intents and
    # live queued refs. Hints can never authorize a worker on their own.
    for hint in coordinator.inbox.queue:
        if len(found) >= count - 1:
            break
        if hint.index != index or hint.run == first["run_id"] or hint.attempt != 1:
            continue
        if coordinator.held.get((index, hint.run), 0) > time.monotonic():
            continue
        intent = pr.intent_for(route, hint.head)
        if not matches(intent, primary["base"], workflow):
            continue
        other = pilot.api("GET", f"/repos/{route.repository}/actions/runs/{hint.run}")
        if (
            other["id"] == hint.run
            and other["head_sha"] == hint.head
            and participant(route, primary, other, workflow)
            and other["head_branch"] == intent["branch"]
        ):
            found.append(hint.run)
    if found or len(jobs) < 2 or len(jobs) != len(cfg["workflows"][workflow]["jobs"]) - 1:
        return found
    # Never open more work while another guest is live. Re-read every owner,
    # review, base, ref, workflow and prior result via the one submission path.
    for row in eligible_rows(coordinator, route, primary):
        if len(found) >= count - 1 or coordinator.stopping.is_set():
            break
        number, head = row["number"], row["headRefOid"]
        try:
            if pilot.github_rate_limit_delay(0, reserve=1500):
                break
            if pr.workflow(pilot.api, route, head, cfg["workflows"]) != workflow:
                continue
            run = coordinator.submit(state, route, number, head)
            # The head-filtered workflow listing can lag creation by several
            # seconds. Poll only the read path of this exact durable intent.
            for delay in (5, 6, 9):
                if run is not None or coordinator.stopping.wait(delay):
                    break
                run = coordinator.published(route, number, head)
            if run is None:
                break
            if participant(route, primary, run, workflow) and run["id"] not in found:
                found.append(run["id"])
        except pilot.GitHubRateLimited:
            raise
        except Exception as exc:
            coordinator.recheck[route.repository, number, head, row["baseRefOid"]] = time.monotonic() + 180
            log("submission_held", repo=route.repository, pr=number, head=head, reason=type(exc).__name__)
            break
    return found


def gather(coordinator, state, route, jobs, workflow, log):
    extra = runs(coordinator, state, route, jobs, workflow, log)
    if not extra:
        return list(jobs)
    ready = list(jobs)
    for run_id in extra:
        if coordinator.stopping.is_set():
            break
        try:
            current, siblings, _ = cohort.reconcile(pilot.api, route, run_id, coordinator.package)
            intent = pr.intent_for(route, current.sha)
            primary = pr.intent_for(route, jobs[0]["head_sha"])
            require(
                current.workflow_blob == workflow
                and current.run_id == run_id
                and current.attempt == 1
                and matches(primary, primary["base"], workflow)
                and matches(intent, primary["base"], workflow)
                and primary["number"] != intent["number"]
                and current.sha != primary["head"],
                "unrelated PR group",
            )
            if len(ready) + len(siblings) <= 16:
                ready.extend(siblings)
        except pilot.GitHubRateLimited:
            raise
        except Exception as exc:
            coordinator.refuse(route, run_id, exc)
    return ready


def finish(coordinator, state, route, primary, entries, log):
    # The standard coordinator owns the primary. Store independent receipts
    # for completed peers and recover any outstanding run through the inbox.
    for run_id in sorted({j["run_id"] for j in entries if j["run_id"] != primary}):
        if coordinator.stopping.is_set():
            break
        try:
            run = pilot.api("GET", f"/repos/{route.repository}/actions/runs/{run_id}")
            if run["status"] != "completed":
                continue
            if run["conclusion"] != "success":
                log("failed_run", repo=route.repository, run=run_id, result=run["conclusion"])
                continue
            current, ready, completed = cohort.reconcile(
                pilot.api, route, run_id, coordinator.package, terminal=True
            )
            require(
                current.sha == run["head_sha"] and current.attempt == run["run_attempt"] and not ready,
                "changed sibling result",
            )
            coordinator.remember(state, current, completed)
        except pilot.GitHubRateLimited:
            raise
        except Exception as exc:
            coordinator.refuse(route, run_id, exc)
    coordinator.inbox.next = 0
