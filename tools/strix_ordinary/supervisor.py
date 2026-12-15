"""One foreground coordinator. Run one exact worker, then reconcile before the next."""

import argparse
import fcntl
import json
import os
import signal
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from runner_fleet.single_probe import (
    STATE_DIRECTORY,
    manager_stopped,
    validate_state_directory,
    verify_deployed_guard,
    verify_host_lifetime_policy,
)
from runner_fleet.state import State
from tools import strix_pilot as pilot
from tools.runner_fleet.direct_routing import queued_jobs
from tools.runner_fleet.github_jobs import inventory
from tools.runner_fleet.storage_identity import storage_identity
from . import cohort, submission as pr, release as rel, proof
from .admission import SerialAdmission
from .release import OWNER, require

api = pilot.api


def log(event, **fields):
    print(json.dumps(dict(event=event, **fields), sort_keys=True), flush=True)


def capacity():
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
    rel.observe("idle")
    return pilot.admission_budget(STATE_DIRECTORY, [], 0, storage_identity, minimum_memory=9 * pilot.GIB)


def worker(route, job, workflow, package):
    def bind(route, job, workflow):
        cohort.live_job(api, route, job, workflow, package)

    admission = SerialAdmission(route, job, workflow, bind, ordinary=pilot.is_shared_validation_route(route))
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
    def __init__(self, package, stopping):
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
        self.follow = None
        self.pending = None
        self.cursor = 0
        self.held = {}
        self.last_idle = 0

    def remember(self, state, current, completed):
        key = "strix-qualified:" + current.key
        record = dict(
            repo=current.route.repository,
            head=current.sha,
            workflow=current.workflow_blob,
            run=current.run_id,
            attempt=current.attempt,
            jobs=completed,
        )
        with state.lock(), state.transaction():
            require(not state.active(), "unresolved capacity after run")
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
        capacity()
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
            child.join()
        finally:
            child.join()
        # Process status alone never releases another job.
        require(child.exitcode == 0, "worker stopped without a verified success")
        job = api("GET", f"/repos/{route.repository}/actions/jobs/{job['id']}")
        rel.observe("idle")
        require(not inventory(api, f"/repos/{route.repository}/actions/runners", "runners"), "runner remains")
        pins = self.package["pins"] if pilot.is_shared_validation_route(route) else None
        log("released", **proof.teardown(route, job, workflow, pins))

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
            rel.observe("idle")
            self.remember(state, current, completed)
            self.follow = None
            return True
        if ready:
            self.dispatch(route, ready[0], current.workflow_blob)
        else:
            self.stopping.wait(8)
        return False

    def submit(self, state, route, number, head):
        cfg = self.package["repos"][route.repository]
        intent = pr.intent_for(route, head)
        if not intent:
            require(not self.stopping.is_set(), "draining")
            intent = pr.publish(state, api, route, number, head, cfg, capacity)
            log(
                "submitted",
                repo=route.repository,
                pr=number,
                head=head,
                ref=intent["branch"],
                auto=bool(intent["auto"]),
            )
        require(
            intent["head"] == head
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
        candidates = []

        def scan(route):
            try:
                base, rows = pr.rows(route)
                cfg = self.package["repos"][route.repository]
                return [(route, p) for p in rows if pr.eligible(route, p, base, exceptional=cfg.get("retry"))]
            except (KeyError, ValueError, TypeError, subprocess.SubprocessError) as exc:
                log("pr_read_held", repo=route.repository, reason=type(exc).__name__)
                return []

        with ThreadPoolExecutor(max_workers=2) as pool:
            for group in pool.map(scan, self.ordinary.values()):
                candidates.extend(group)
        for route, row in sorted(candidates, key=lambda x: rank(*x)):
            if self.stopping.is_set():
                return False
            number, head = row["number"], row["headRefOid"]
            if pr.intent_for(route, head) is not None:
                continue
            try:
                run = self.submit(state, route, number, head)
                self.pending = (route, number, head, time.monotonic())
                if run:
                    self.follow = (route, run["id"])
                    self.pending = None
                return True
            except (ValueError, pilot.RoutingError, pilot.GitHubRejected) as exc:
                log("submission_held", repo=route.repository, pr=number, head=head, reason=str(exc)[:140])
        return False

    def poll(self, state):
        if self.pending:
            route, number, head, since = self.pending
            run = self.submit(state, route, number, head)
            if run is not None:
                self.follow = (route, run["id"])
                self.pending = None
            elif time.monotonic() - since > 120:
                log("unconfirmed_submission", repo=route.repository, pr=number, head=head)
                self.pending = None
            else:
                self.stopping.wait(8)
                return
        if self.follow:
            route, run_id = self.follow
            run = api("GET", f"/repos/{route.repository}/actions/runs/{run_id}")
            if run["status"] == "completed" and run["conclusion"] != "success":
                log("failed_run", run=run_id, repo=route.repository, result=run["conclusion"])
                self.follow = None
                return
            self.progress(state, route, run)
            return
        # Refresh all native queue routes, with a bounded exclusion of refused
        # jobs. A refused job must never monopolize the next scan.
        self.held = {k: t for k, t in self.held.items() if t > time.monotonic()}
        selected = pilot.next_queued_job(self.routes, self.cursor, active_single_runs=self.held)
        if selected:
            index, run_id, job_id = selected
            route = self.routes[index]
            self.cursor = (index + 1) % len(self.routes)
            try:
                if pilot.is_shared_validation_route(route):
                    run = api("GET", f"/repos/{route.repository}/actions/runs/{run_id}")
                    self.progress(state, route, run)
                    if run["status"] != "completed":
                        self.follow = (route, run_id)
                else:
                    attempt, jobs = queued_jobs(api, route, run_id, actor_ids={OWNER})
                    (job,) = [item for item in jobs if item["id"] == job_id]
                    self.dispatch(route, job, attempt.workflow_blob)
                return
            except (ValueError, KeyError, TypeError, pilot.GitHubRejected) as exc:
                self.held[index, run_id] = time.monotonic() + 300
                log("job_held", repo=route.repository, run=run_id, job=job_id, reason=str(exc)[:140])
        if not self.next_pr(state):
            if time.monotonic() - self.last_idle > 600:
                log("idle", eligible=0)
                self.last_idle = time.monotonic()
            self.stopping.wait(45)

    def watch(self):
        state = State(STATE_DIRECTORY)
        try:
            while not self.stopping.is_set():
                try:
                    require(rel.verify() == self.package, "release changed")
                    require(not state.active(), "unresolved guest or reservation")
                    if pilot.github_rate_limit_delay(0, reserve=400):
                        raise pilot.GitHubRateLimited("reserve for cleanup")
                    if not self.tether_done:
                        self.qualify(state)
                    else:
                        self.poll(state)
                except (
                    pilot.GitHubRateLimited,
                    pilot.GitHubUnavailable,
                    pilot.GitHubRejected,
                    pilot.CapacityUnavailable,
                    ValueError,
                    KeyError,
                    TypeError,
                    OSError,
                    sqlite3.Error,
                    subprocess.SubprocessError,
                ) as exc:
                    log("hold", reason=type(exc).__name__, detail=str(exc)[:150])
                    if self.follow:
                        # Re-discover against fresh PR, run and claim state.
                        route, run_id = self.follow
                        self.held[self.routes.index(route), run_id] = time.monotonic() + 120
                        self.follow = None
                    self.stopping.wait(25)
        finally:
            state.db.close()


def watch(package):
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    fd = os.open(
        STATE_DIRECTORY / "serial-coordinator.lock",
        os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        log("started", release=package["release"], epoch=package["epoch"])
        Coordinator(package, stopping).watch()
    finally:
        os.close(fd)
