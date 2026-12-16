"""One foreground coordinator. Run one exact worker, then reconcile before the next."""

import argparse
import fcntl
import json
import os
import signal
import time
from collections.abc import Iterator
from threading import Event
from typing import Any

from tools import strix_pilot as pilot
from tools.runner_fleet.direct_routing import queued_jobs
from tools.runner_fleet.github_jobs import Route, inventory

from . import cohort, proof
from . import release as rel
from . import submission as pr
from .admission import SerialAdmission
from .inbox import Hint, Inbox
from .release import OWNER, require

api = pilot.api


def log(event, **fields):
    print(json.dumps(dict(event=event, **fields), sort_keys=True), flush=True)


def capacity(package=None, *, staged=False):
    from runner_fleet.single_probe import (
        STATE_DIRECTORY,
        manager_stopped,
        validate_state_directory,
        verify_deployed_guard,
        verify_host_lifetime_policy,
    )
    from tools.runner_fleet.storage_identity import storage_identity

    require(STATE_DIRECTORY == rel.STATE, "native state directory changed")
    manager_stopped()
    verify_host_lifetime_policy()
    verify_deployed_guard()
    validate_state_directory(STATE_DIRECTORY)
    require(
        not (
            pilot.mixed_slots_enabled() or pilot.light_slot_enabled() or pilot.third_ordinary_slot_enabled()
        ),
        "expanded capacity is not qualified",
    )
    if staged and package and ("network_predecessor" in package or "sizing_predecessor" in package):
        mode = "staged-sizing-idle" if "sizing_predecessor" in package else "staged-network-idle"
        observed = rel.observe(mode)
        require(
            observed["digest"] == rel.sha(rel.canonical(package))
            and observed["owners"]
            == rel.parse(rel.read(rel.RUNTIME / package["recovery"]["file"]))["owners"],
            "staged inventory changed",
        )
    else:
        rel.live_snapshot(None if staged else package, "idle")
    return pilot.admission_budget(
        STATE_DIRECTORY, [], 0, storage_identity, minimum_memory=discovery_floor(package)
    )


def discovery_floor(package):
    # Discovery is allowed if one small VM could fit. Admission still charges
    # each selected VM's full limit plus the reserve, including during refill.
    if package and "host_guests" in package and package.get("pool", {}).get("continuous"):
        from .pool_schedule import COMPACT_LIMIT

        return COMPACT_LIMIT + pilot.PARALLEL_HOST_MEMORY_RESERVE
    return 9 * pilot.GIB


def worker(route, job, workflow, package):
    def bind(route, job, workflow):
        cohort.live_job(api, route, job, workflow, package)

    admission = SerialAdmission(route, job, workflow, bind, ordinary=pilot.is_shared_validation_route(route))
    launch(route, job, package, admission)


def launch(route, job, package, admission):
    require(admission.package == package, "worker package changed")
    args = argparse.Namespace(
        lane="direct",
        route=route,
        run_id=job["run_id"],
        job_id=job["id"],
        name=None,
        routes_path=rel.ROUTES,
        batch=None,
        verified_image=None,
    )
    raise SystemExit(pilot.run(args, serial=admission))


def recover_registration(state, routes, package):
    """Retry only a known offline registration after independent physical teardown."""
    with state.lock():
        active = state.active()
        if package.get("pool", {}).get("continuous"):
            from . import pool_recovery

            require(
                len({r["slot"] for r in active}) == len(active)
                and all(
                    r["phase"] == "uncertain"
                    and r["slot"] in package["slots"]
                    and (proof.registration_pending(r) or pool_recovery.pending(r))
                    for r in active
                ),
                "unresolved slot during recovery",
            )
            for r in active:
                if pool_recovery.pending(r):
                    decision = pool_recovery.reconcile(state, r, routes, package)
                    log(
                        "unassigned_recovered",
                        repo="newdarwindev/" + r["repository"],
                        job=decision["job"],
                        slot=r["slot"],
                    )
                    return
        row, *others = active
        require(
            len({r["slot"] for r in active}) == len(active)
            and all(
                r["phase"] == "uncertain" and r["slot"] in package["slots"] and proof.registration_pending(r)
                for r in active
            ),
            "capacity is still in use or requires physical review",
        )
        details = row["details"]
        scope = details["serial_claim"]
        repo = "newdarwindev/" + row["repository"]
        (route,) = [r for r in routes if r.repository == repo and r.workflow_id == scope["workflow_id"]]
        require(
            scope["release"] == rel.sha(rel.canonical(package))
            and rel.verify() == package
            and scope["workflow"] in (route.workflow_blob, *route.additional_workflow_blobs)
            and scope["id"] == row["requested_job"],
            "different registration scope",
        )
        result = details["pilot_result"]
        require(
            rel.live_snapshot(package, "idle")["owners"][row["slot"]] == result["vm_stop"]["owner"],
            "VM owner changed",
        )
        job = api("GET", f"/repos/{repo}/actions/jobs/{row['requested_job']}")
        observed, claim = proof.ledger_row(route, job, package, pending=True)
        require(observed == row, "durable recovery identity changed")
        pins = package["pins"] if pilot.is_shared_validation_route(route) else None
        proof.check_result(row, claim, job, scope["workflow"], pins, allow_failure=True, pending=True)
        proof.sealed_payload(row)
        # remove_owned_runner checks the name, ID, label and idle/offline state
        # immediately before any removal, including after a lost response.
        pilot.remove_owned_runner(repo, row["runner_name"], scope["label"], details["runner_id"])
        remaining = inventory(api, f"/repos/{repo}/actions/runners", "runners")
        known = {
            (r["runner_name"], r["details"]["runner_id"])
            for r in others
            if r["repository"] == row["repository"]
        }
        require(all((r.get("name"), r.get("id")) in known for r in remaining), "registration remains")
        require(
            state.active() == active
            and rel.live_snapshot(package, "idle")["owners"][row["slot"]] == result["vm_stop"]["owner"]
            and rel.verify() == package,
            "changed state during reconciliation",
        )
        receipt = dict(
            runner_id=details["runner_id"],
            runner_name=row["runner_name"],
            job_id=row["requested_job"],
            resource=row["id"],
            absent=True,
            generation=scope["generation"],
            invocation=result["vm_stop"]["invocation"],
            original_report=rel.sha(rel.canonical(result)),
        )
        state.update(row, "destroyed", registration_recovery=receipt)
        proof.teardown(route, job, scope["workflow"], pins, package=package, allow_failure=True)
        log("registration_recovered", repo=repo, job=job["id"], runner_id=details["runner_id"])


def rank(route, row):
    # All component validation precedes composition. Preserve explicitly enabled
    # auto-merge and process it after the heads that share the current main.
    return (
        route.repository == "newdarwindev/runspindle",
        bool(row["autoMergeRequest"]),
        route.repository,
        row["number"],
    )


class Coordinator:
    def __init__(self, package: dict[str, Any], stopping: Event) -> None:
        self.package = package
        self.stopping = stopping
        self.routes = pilot.load_routes(rel.ROUTES)
        self.ordinary = {r.repository: r for r in self.routes if pilot.is_shared_validation_route(r)}
        require(
            set(self.ordinary) == set(package["repos"])
            and all(
                package["repos"][name]["repository_id"] == r.repository_id
                and package["repos"][name]["workflow_id"] == r.workflow_id
                for name, r in self.ordinary.items()
            ),
            "incomplete ordinary route set",
        )
        self.core_done = self.tether_done = False
        self.follow: tuple[Route, int] | None = None
        self.pending: tuple[Route, int, str, float] | None = None
        self.cursor = 0
        self.prefer_validation: bool | None = None
        self.turn_cursors = {True: 0, False: 0}
        self.held: dict[tuple[int, int], float] = {}
        self.recheck: dict[tuple[str, int, str, str], float] = {}
        self.inbox = Inbox(self.routes, package, log)
        self.turn_for_pr = False
        self.no_job_since: dict[tuple[str, int], float] = {}
        self.last_idle = 0.0

    def remember(self, state, current, completed, *, stream=None):
        key = "strix-qualified:" + current.key
        record = dict(
            repo=current.route.repository,
            head=current.sha,
            workflow=current.workflow_blob,
            run=current.run_id,
            attempt=current.attempt,
            jobs=completed,
        )
        with stream.lock() if stream is not None else state.lock(), state.transaction():
            if stream is None:
                require(not state.active(), "unresolved capacity after run")
            else:
                stream.others(current.route, current.run_id)
            previous = state.get(key)
            if previous is None:
                state.db.execute("INSERT INTO control VALUES(?,?)", (key, rel.canonical(record).decode()))
            else:
                require(previous == record, "completed cohort changed")
        log(
            "qualified",
            repo=current.route.repository,
            run=current.run_id,
            attempt=current.attempt,
            head=current.sha,
            jobs=len(completed),
            aggregate=completed[-1]["job"],
        )

    def dispatch(self, route, job, workflow):
        if self.stopping.is_set():
            return
        capacity(self.package)
        log(
            "pickup",
            repo=route.repository,
            job=job["id"],
            name=job["name"],
            head=job["head_sha"],
            attempt=job["run_attempt"],
            run=job["run_id"],
        )
        child = pilot.get_context("fork").Process(target=worker, args=(route, job, workflow, self.package))
        child.start()
        try:
            while child.is_alive():
                child.join(15)
                if child.is_alive() and not self.stopping.is_set():
                    try:
                        if self.inbox.next <= time.monotonic() and not pilot.github_rate_limit_delay(
                            0, reserve=650
                        ):
                            self.inbox.sample()
                    except Exception as exc:
                        log("inventory_deferred", reason=type(exc).__name__)
        finally:
            child.join()
        # Process status alone never releases another job.
        require(child.exitcode in (0, 1), "interrupted worker requires reconciliation")
        job = api("GET", f"/repos/{route.repository}/actions/jobs/{job['id']}")
        rel.live_snapshot(self.package, "idle")
        require(not inventory(api, f"/repos/{route.repository}/actions/runners", "runners"), "runner remains")
        pins = self.package["pins"] if pilot.is_shared_validation_route(route) else None
        require((child.exitcode == 0) == (job["conclusion"] == "success"), "worker and terminal job disagree")
        result = proof.teardown(route, job, workflow, pins, package=self.package, allow_failure=True)
        log("released", repo=route.repository, conclusion=job["conclusion"], **result)
        if job["conclusion"] != "success":
            log(
                "failed_job",
                repo=route.repository,
                run=job["run_id"],
                job=job["id"],
                result=job["conclusion"],
            )

    def dispatch_ready(self, state: Any, route: Route, jobs: list[dict[str, Any]], workflow: str) -> None:
        if "pool" in self.package:
            from .pool_dispatch import dispatch
            from .pool_schedule import authorized_trial

            require(authorized_trial(self, route, jobs), "unqualified capacity trial")

            dispatch(self, state, route, jobs, workflow, log, lambda: capacity(self.package))
            # Rotate only at a clean dispatch boundary. Do not turn an inventory
            # hint, a failed preflight or an unfinished handoff into a new claim.
            if self.tether_done and self.package["pool"].get("continuous") and not self.stopping.is_set():
                validation = self.ordinary.get(route.repository) == route
                self.turn_cursors[validation] = (self.routes.index(route) + 1) % len(self.routes)
                self.prefer_validation = not validation
        else:
            self.dispatch(route, jobs[0], workflow)

    def progress(self, state, route, run, *, expected=None):
        if expected:
            require(
                run["head_sha"] == expected["head"]
                and run["head_branch"] == expected["branch"]
                and run["id"] == expected["run"]
                and run["run_attempt"] == expected["attempt"],
                "attempt outside the authorized scope",
            )
        terminal = run["status"] == "completed"
        current, ready, completed = cohort.reconcile(api, route, run["id"], self.package, terminal=terminal)
        require(
            current.sha == run["head_sha"] and current.attempt == run["run_attempt"],
            "changed workflow attempt",
        )
        if terminal:
            rel.live_snapshot(self.package, "idle")
            self.remember(state, current, completed)
            self.follow = None
            self.no_job_since.pop((route.repository, run["id"]), None)
            return True
        if ready:
            self.no_job_since.pop((route.repository, run["id"]), None)
            self.dispatch_ready(state, route, ready, current.workflow_blob)
        else:
            stamp = self.no_job_since.setdefault((route.repository, run["id"]), time.monotonic())
            if expected is None:
                require(time.monotonic() - stamp < 90, "no job ready on this run")
            self.stopping.wait(8)
        return False

    def submit(self, state, route, number, head, *, stream=None):
        cfg = self.package["repos"][route.repository]
        intent = pr.intent_for(route, head)
        if not intent:
            require(not self.stopping.is_set(), "draining")
            intent = pr.publish(
                state, api, route, number, head, cfg, lambda: capacity(self.package), stream=stream
            )
            log(
                "submitted",
                repo=route.repository,
                pr=number,
                head=head,
                ref=intent["branch"],
                auto=bool(intent["auto"]),
            )
        return self.published(route, number, head)

    def published(self, route, number, head):
        """Read an acknowledged publication without access to a write path."""
        intent = pr.intent_for(route, head)
        require(
            intent
            and intent["head"] == head
            and intent["number"] == number
            and intent["branch"] == pr.branch_for(number, head),
            "stored publication differs",
        )
        runs = [row for row in pr.existing(api, route, head) if row["head_branch"] == intent["branch"]]
        if not runs:
            return None
        (run,) = runs
        require(
            run["run_attempt"] == 1
            and run["event"] == "push"
            and run["head_sha"] == head
            and run["workflow_id"] == route.workflow_id
            and run["repository"]["id"] == run["head_repository"]["id"] == route.repository_id
            and run["actor"]["id"] == run["triggering_actor"]["id"] == OWNER,
            "unexpected submitted workflow identity",
        )
        return run

    def qualify(self, state):
        if not self.core_done:
            spec = self.package["core"]
            route = self.ordinary[cohort.CORE]
            run = api("GET", f"/repos/{route.repository}/actions/runs/{spec['run']}")
            if run["run_attempt"] == 1:
                cohort.validate_predecessor(run, spec)
                self.stopping.wait(15)
                return
            self.core_done = self.progress(state, route, run, expected=spec)
            return
        if not self.tether_done:
            spec = self.package["tether"]
            route = self.ordinary[spec["repo"]]
            run = self.submit(state, route, spec["number"], spec["head"])
            if run is None:
                self.stopping.wait(10)
                return
            self.tether_done = self.progress(
                state,
                route,
                run,
                expected={
                    "run": run["id"],
                    "branch": pr.branch_for(spec["number"], spec["head"]),
                    "head": spec["head"],
                    "attempt": 1,
                },
            )

    def next_pr(self, state):
        now = time.monotonic()
        self.recheck = {key: value for key, value in self.recheck.items() if value > now}
        trial = None
        if "pool" in self.package and not self.package["pool"].get("refill"):
            from . import pool_schedule

            digest = rel.sha(rel.canonical(self.package))
            if not state.get(pool_schedule.key(digest, 4)):
                trial = pool_schedule.ceiling(state, self.package)

        def priority(pair):
            route, row = pair
            tier, auto, repo, number = rank(route, row)
            fit = trial is not None and pool_schedule.fits_trial(route, self.package["repos"][repo], trial)
            return tier, auto, not fit, repo, number

        for route, row in sorted(self.inbox.heads, key=priority):
            if self.stopping.is_set():
                return False
            number, head = row["number"], row["headRefOid"]
            key = (route.repository, number, head, row["baseRefOid"])
            if key in self.recheck:
                continue
            try:
                # An uncertain write is read back by its recorded immutable ref.
                # submit never creates a second ref if an intent already exists.
                run = self.submit(state, route, number, head)
                if run and self.held.get((self.routes.index(route), run["id"]), 0) > time.monotonic():
                    continue
                if run is not None and run["status"] == "completed":
                    self.recheck[key] = now + 300
                    continue
                self.pending = (route, number, head, time.monotonic()) if run is None else None
                if run:
                    self.follow = (route, run["id"])
                self.turn_for_pr = False
                return True
            except pilot.GitHubRateLimited:
                raise
            except Exception as exc:
                self.recheck[key] = now + 180
                log("submission_held", repo=route.repository, pr=number, head=head, reason=type(exc).__name__)
        return False

    def refuse(self, route, run_id, exc):
        self.held[self.routes.index(route), run_id] = time.monotonic() + 120
        self.no_job_since.pop((route.repository, run_id), None)
        if self.follow == (route, run_id):
            self.follow = None
        log("run_held", repo=route.repository, run=run_id, reason=type(exc).__name__)

    def queued_hints(self) -> Iterator[Hint]:
        """Alternate validation streams and single-guest work when both are queued."""
        if self.prefer_validation is None:
            yield from self.inbox.available(self.cursor, self.held)
            return
        # Keep independent route positions. Otherwise every return from a
        # validation stream can send us back to the first auxiliary route.
        for validation in (self.prefer_validation, not self.prefer_validation):
            for hint in self.inbox.available(self.turn_cursors[validation], self.held):
                route = self.routes[hint.index]
                is_validation = self.ordinary.get(route.repository) == route
                if is_validation == validation:
                    yield hint

    def poll(self, state: Any) -> None:
        if self.pending:
            route, number, head, since = self.pending
            try:
                run = self.published(route, number, head)
                if run is not None:
                    self.follow = (route, run["id"])
                    self.pending = None
                elif time.monotonic() - since >= 120:
                    log("unconfirmed_submission", repo=route.repository, pr=number, head=head)
                    self.pending = None
                    # Do not wait indefinitely on the first missing event.
                    for r, row in self.inbox.heads:
                        if r == route and row["number"] == number:
                            self.recheck[(r.repository, number, head, row["baseRefOid"])] = (
                                time.monotonic() + 300
                            )
                else:
                    self.stopping.wait(8)
                    return
            except Exception:
                self.pending = None
                raise
        if self.follow:
            route, run_id = self.follow
            run = api("GET", f"/repos/{route.repository}/actions/runs/{run_id}")
            if run["status"] == "completed" and run["conclusion"] != "success":
                log("failed_run", run=run_id, repo=route.repository, result=run["conclusion"])
                self.follow = None
                self.inbox.next = 0
                return
            if self.progress(state, route, run):
                self.inbox.next = 0
            return

        self.held = {key: stamp for key, stamp in self.held.items() if stamp > time.monotonic()}
        if self.turn_for_pr and self.next_pr(state):
            return
        for hint in self.queued_hints():
            if self.stopping.is_set():
                return
            route = self.routes[hint.index]
            self.cursor = (hint.index + 1) % len(self.routes)
            try:
                if pilot.is_shared_validation_route(route):
                    run = api("GET", f"/repos/{route.repository}/actions/runs/{hint.run}")
                    require(
                        run["run_attempt"] == hint.attempt
                        and run["head_sha"] == hint.head
                        and run["status"] in cohort.LIVE,
                        "expired run hint",
                    )
                    self.follow = (route, hint.run)
                    self.progress(state, route, run)
                else:
                    attempt, jobs = queued_jobs(api, route, hint.run, actor_ids={OWNER})
                    require(
                        attempt.attempt == hint.attempt and attempt.sha == hint.head and jobs,
                        "stale or empty direct run",
                    )
                    # A workflow_run may refer to an earlier main after a
                    # second merge. Reject obsolete jobs before starting a
                    # worker. Every admitted worker repeats this live check.
                    run = api("GET", f"/repos/{route.repository}/actions/runs/{hint.run}")
                    require(
                        run["id"] == hint.run
                        and run["run_attempt"] == hint.attempt
                        and run["head_sha"] == hint.head
                        and run["workflow_id"] == route.workflow_id
                        and run["status"] in cohort.LIVE
                        and route.accepts_source(run["event"], run["head_branch"])
                        and run["actor"]["id"] == run["triggering_actor"]["id"] == OWNER,
                        "direct run changed before scheduling",
                    )
                    cohort.source(api, route, run, attempt.workflow_blob, self.package)
                    self.dispatch_ready(
                        state, route, sorted(jobs, key=lambda job: job["id"]), attempt.workflow_blob
                    )
                self.turn_for_pr = True
                return
            except pilot.GitHubRateLimited:
                raise
            except Exception as exc:
                self.refuse(route, hint.run, exc)
                # Keep rotations fair, but never continue through a capacity hold.
                if state.active():
                    raise
        if not self.next_pr(state):
            if time.monotonic() - self.last_idle > 600:
                log(
                    "waiting",
                    live=len(self.inbox.queue),
                    candidates=len(self.inbox.heads),
                    unavailable=len(self.inbox.failures),
                    held=len(self.held),
                )
                self.last_idle = time.monotonic()
            self.stopping.wait(min(45, max(1, self.inbox.next - time.monotonic())))

    def tick(self, state):
        require(rel.verify() == self.package, "release changed")
        if pilot.github_rate_limit_delay(0, reserve=500):
            raise pilot.GitHubRateLimited("reserve for observation and cleanup")
        # Always observe changes, even while waiting for a qualification or
        # operational hold. These snapshots have no authority to run anything.
        self.inbox.sample()
        if self.stopping.is_set():
            return
        if state.active():
            for _ in range(len(state.active())):
                recover_registration(state, self.routes, self.package)
            require(not state.active(), "unresolved guest or reservation")
        if not self.tether_done:
            self.qualify(state)
        else:
            self.poll(state)

    def loop(self, state):
        consecutive = 0
        while not self.stopping.is_set():
            try:
                self.tick(state)
                consecutive = 0
            except Exception as exc:
                # Fail closed for this iteration. Never admit the next job on
                # unknown state, never drop the watcher on a malformed response.
                consecutive = min(consecutive + 1, 6)
                if self.follow:
                    self.refuse(*self.follow, exc)
                if isinstance(exc, pilot.GitHubRateLimited):
                    try:
                        wait = max(30, min(300, pilot.github_rate_limit_delay(60, reserve=500)))
                    except Exception:
                        wait = 60
                else:
                    wait = min(60, 2**consecutive)
                log(
                    "hold",
                    reason=type(exc).__name__,
                    delay=wait,
                    phase=(
                        "core" if not self.core_done else "tether" if not self.tether_done else "dispatch"
                    ),
                )
                self.stopping.wait(wait)

    def watch(self):
        from runner_fleet.state import State

        state = State(rel.STATE)
        try:
            self.loop(state)
        finally:
            state.db.close()


def watch(package):
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    fd = os.open(
        rel.STATE / "serial-coordinator.lock",
        os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if package.get("pool", {}).get("continuous"):
            from .pool_quota import Budget

            require(pilot.POOL_BUDGET is None, "duplicate REST quota owner")
            pilot.POOL_BUDGET = Budget(pilot.get_context("fork"), log)
        log("started", release=package["release"], epoch=package["epoch"])
        Coordinator(package, stopping).watch()
    finally:
        os.close(fd)
