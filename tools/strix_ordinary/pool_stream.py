"""Fill independently released slots across ordinary runs in one dependency tier."""

import time
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass

from tools import strix_pilot as pilot
from tools.runner_fleet.github_jobs import inventory

from . import cohort
from . import pool_refill as refill
from . import pool_schedule as schedule
from . import pool_slots as slots
from . import release as rel
from . import submission as pr
from .release import require


def root(route):
    return route.repository == "newdarwindev/runspindle"


def shareable(route, job):
    intent = pr.intent_for(route, job["head_sha"])
    if intent:
        return intent["auto"] is None and intent["head"] == job["head_sha"]
    run = pilot.api("GET", f"/repos/{route.repository}/actions/runs/{job['run_id']}")
    return (
        run["id"] == job["run_id"]
        and run["head_branch"] == "main"
        and run["event"] == "push"
        and run["head_sha"] == job["head_sha"]
        and run["run_attempt"] == job["run_attempt"]
    )


@dataclass
class Run:
    route: object
    head: str
    attempt: int
    workflow: str
    due: float = 0
    empty: float = 0


@dataclass
class Worker:
    process: object
    route: object
    job: dict
    workflow: str
    spec: dict
    limit: int


def preference(waiting, workers):
    # Prefer an independent repository where another enrollment lock is
    # available. Keep FIFO within a class and close ready aggregates first.
    current = {w.route.repository for w in workers.values()}

    def rank(item):
        route, job, workflow = waiting[item]
        limit = schedule.continuous_limit(route, job, workflow)
        return (
            job["name"] != "validation / strix-linux-x64",
            limit not in (*schedule.CORE_LIMITS, pilot.STANDARD_GUEST_MEMORY_LIMIT),
            route.repository in current,
            job["name"] != "validation / component",
        )

    positions = range(len(waiting))
    return sorted(positions, key=rank) if workers else list(positions)


def pick(waiting, workers, budget, credit, *, oldest=False):
    # Long jobs are useful on flexible slots. Keep slot three available for
    # small profiles. Prefer older runs and finish their dependency checks.
    free = set(range(4)) - set(workers)
    limits = [w.limit for w in workers.values()]
    extra = max(
        (pilot.guest_disk_plan(w.route)[1] for w in workers.values()), default=0
    )
    profiles = [
        (
            schedule.continuous_limit(route, job, workflow),
            pilot.guest_disk_plan(route)[1],
            pos,
        )
        for pos, (route, job, workflow) in enumerate(waiting)
    ]
    smallest = sorted(profiles)
    best, width = None, 0
    if oldest and profiles:
        # Bound bypasses. Drain for an older job only when a fresh observation
        # suggests it can run alone. No predicted credit enters the launch.
        value, overlay, _ = profiles[0]
        try:
            schedule.require_budget(
                budget | {"available_memory": budget["available_memory"] + credit},
                [value],
                overlay,
            )
        except pilot.CapacityUnavailable:
            oldest = False
    for index in [0] if oldest and profiles else preference(waiting, workers):
        limit, disk, pos = profiles[index]
        usable = [s for s in sorted(free) if refill.permitted(s, limit)]
        if not usable:
            continue
        proposed = limits + [limit]
        reserve = max(extra, disk)
        try:
            schedule.require_budget(budget, proposed, reserve, credit)
        except pilot.CapacityUnavailable:
            continue
        slot = 3 if 3 in usable else usable[0]
        # Maximize the number of independent jobs that fit, even at startup.
        # FIFO breaks equal-width ties when no workers are running.
        left = free - {slot}
        for value, overlay, other in smallest:
            if not left:
                break
            if other == pos:
                continue
            choices = [s for s in sorted(left) if refill.permitted(s, value)]
            if not choices:
                continue
            try:
                schedule.require_budget(
                    budget, proposed + [value], max(reserve, overlay), credit
                )
            except pilot.CapacityUnavailable:
                continue
            proposed.append(value)
            reserve = max(reserve, overlay)
            left.remove(3 if 3 in choices else choices[0])
        if len(proposed) > width:
            best, width = (pos, slot, limit), len(proposed)
        if width == 4:
            break
    return best


class Stream:
    def __init__(self, owner, state, log):
        self.owner, self.state, self.log = owner, state, log
        self.package = owner.package
        self.digest = rel.sha(rel.canonical(self.package))
        self.ctx = pilot.get_context("fork")
        self.book = slots.Book(self.ctx, uuid.uuid4().hex)
        self.workers = {}
        self.waiting = []
        self.runs = {}
        self.seen = set()
        # A GitHub workflow rerun keeps its run ID and advances run_attempt.
        # Retain the run binding to reject a second run for the same head, but
        # let the same run ID progress through a new attempt after old work drains.
        self.sent = {}
        self.retried = set()
        self.published = {}
        self.admitted = set()
        self.started = time.monotonic()
        self.rescan = 0
        self.credit = 0
        self.composition = None
        self.last_report = None
        self.skipped = 0

    def compatible(self, route):
        return (
            self.owner.ordinary.get(route.repository) == route
            and root(route) == self.composition
            and pilot.is_shared_validation_route(route)
        )

    def owned(self):
        rows = self.book.rows(self.state, self.package, self.digest)
        for s, row in rows.items():
            w = self.workers[s]
            require(
                row["requested_job"] == w.job["id"]
                and "newdarwindev/" + row["repository"] == w.route.repository,
                "slot owner changed",
            )
        return rows

    @contextmanager
    def lock(self):
        # Do not hold the manager during GitHub reads or while another slot boots.
        deadline = time.monotonic() + 8
        with ExitStack() as stack:
            while True:
                try:
                    stack.enter_context(self.state.lock())
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.2)
            yield

    def authorize(self, route, head):
        require(
            self.compatible(route)
            and not self.owner.stopping.is_set()
            and self.owner.core_done
            and self.owner.tether_done
            and self.package["pool"]["continuous"]["runs"]
            > len(self.runs) + len(self.published)
            and (route.repository, head) not in self.sent
            and all(r.head != head or r.route != route for r in self.runs.values())
            and rel.verify() == self.package,
            "unauthorized concurrent publication",
        )
        self.owned()
        schedule.pressure()

    def others(self, route, run_id):
        allowed = set()
        for row in self.owned().values():
            if "newdarwindev/" + row["repository"] != route.repository:
                continue
            require(row["details"]["run_id"] != run_id, "run still owns a guest")
            rid = row["details"].get("runner_id")
            if rid:
                allowed.add((row["runner_name"], rid))
        return allowed

    def add(self, route, jobs, workflow):
        require(self.compatible(route) and jobs, "different tier")
        first = jobs[0]
        rid = first["run_id"]
        current = self.runs.get(rid)
        if current:
            require(
                (current.route, current.attempt, current.head, current.workflow)
                == (route, first["run_attempt"], first["head_sha"], workflow),
                "run changed",
            )
        else:
            require(
                len(self.runs) < 6
                and (rid, first["run_attempt"]) not in self.seen
                and not any(
                    r.route == route and r.head == first["head_sha"]
                    for r in self.runs.values()
                ),
                "duplicate run",
            )
        refill.contract(route, workflow, jobs)
        require(
            all(j["run_id"] == rid and j["id"] not in self.admitted for j in jobs),
            "already assigned job",
        )
        self.runs[rid] = Run(route, first["head_sha"], first["run_attempt"], workflow)
        self.seen.add((rid, first["run_attempt"]))
        self.sent[(route.repository, first["head_sha"])] = rid
        # Start the long partition first. Never insert an unverified downstream job.
        ordered = sorted(
            jobs,
            key=lambda j: (
                j["name"]
                not in ("validation / component", "validation / strix-linux-x64"),
                pilot.mixed_job_memory(route, j, workflow)
                != pilot.STANDARD_GUEST_MEMORY_LIMIT,
            ),
        )
        items = [(route, j, workflow) for j in ordered]
        if first["name"] == "validation / strix-linux-x64":
            self.waiting[:0] = items
        else:
            self.waiting.extend(items)
        self.log(
            "ready",
            repo=route.repository,
            run=rid,
            size=len(items),
            wave=self.book.wave,
        )

    def block(self, route, rid, attempt, exc):
        self.owner.refuse(route, rid, exc)
        self.waiting[:] = [item for item in self.waiting if item[1]["run_id"] != rid]
        self.runs.pop(rid, None)
        self.seen.add((rid, attempt))

    def check(self, route, rid, head, attempt):
        try:
            run = pilot.api("GET", f"/repos/{route.repository}/actions/runs/{rid}")
            require(
                run["id"] == rid
                and run["head_sha"] == head
                and run["run_attempt"] == attempt
                and run["workflow_id"] == route.workflow_id,
                "stale run",
            )
            prior = self.runs.get(rid)
            if prior and (
                prior.attempt != attempt or prior.head != head or prior.route != route
            ):
                busy = any(
                    w.job["run_id"] == rid for w in self.workers.values()
                ) or any(job["run_id"] == rid for _, job, _ in self.waiting)
                require(not busy, "prior attempt still owns work")
                self.runs.pop(rid, None)
                self.seen.discard((rid, prior.attempt))
            terminal = run["status"] == "completed"
            if terminal and run["conclusion"] != "success":
                self.log(
                    "failed_run",
                    repo=route.repository,
                    run=rid,
                    result=run["conclusion"],
                )
                self.runs.pop(rid, None)
                self.seen.add((rid, attempt))
                return
            current, ready, done = cohort.reconcile(
                pilot.api, route, rid, self.package, terminal=terminal, stream=self
            )
            require(
                current.attempt == attempt and current.sha == head, "different attempt"
            )
            if terminal:
                self.owner.remember(self.state, current, done, stream=self)
                self.runs.pop(rid, None)
                self.seen.add((rid, attempt))
                self.owner.inbox.next = 0
            elif ready:
                require(shareable(route, ready[0]), "separate run required")
                self.add(route, ready, current.workflow_blob)
            else:
                now = time.monotonic()
                item = self.runs.setdefault(
                    rid, Run(route, head, attempt, current.workflow_blob)
                )
                item.empty = item.empty or now
                require(now - item.empty < 90, "no jobs ready")
                item.due = now + 8
        except (BlockingIOError, pilot.GitHubUnavailable):
            if rid in self.runs:
                self.runs[rid].due = time.monotonic() + 8
            else:
                self.rescan = time.monotonic() + 8
        except pilot.GitHubRateLimited:
            raise
        except Exception as exc:
            self.block(route, rid, attempt, exc)

    def follow(self):
        busy = {w.job["run_id"] for w in self.workers.values()} | {
            j["run_id"] for _, j, _ in self.waiting
        }
        now = time.monotonic()
        for rid, r in list(self.runs.items()):
            if rid not in busy and now >= r.due:
                self.check(r.route, rid, r.head, r.attempt)
                return True
        return False

    def observe_publication(self):
        now = time.monotonic()
        for key, (route, number, head, start, due) in list(self.published.items()):
            if now < due:
                continue
            try:
                run = self.owner.published(route, number, head)
                if not run and now - start < 90:
                    self.published[key] = (route, number, head, start, now + 6)
                    return False
                del self.published[key]
                if run and (run["id"], run["run_attempt"]) not in self.seen:
                    self.sent[(route.repository, head)] = run["id"]
                    self.check(route, run["id"], head, 1)
                elif not run:
                    self.log(
                        "unconfirmed_submission",
                        repo=route.repository,
                        pr=number,
                        head=head,
                    )
            except pilot.GitHubRateLimited:
                raise
            except Exception as exc:
                self.published.pop(key, None)
                self.log(
                    "submission_held",
                    repo=route.repository,
                    pr=number,
                    head=head,
                    reason=type(exc).__name__,
                )
            return True
        return False

    def supply(self, *, queued_only=False):
        """Open at most one new run per iteration. Prefetch only existing runs."""
        from .supervisor import rank

        now = time.monotonic()
        if self.rescan > now or len(self.runs) + len(self.published) >= 6:
            return False
        # Drain periodically for serialized auxiliary work. A continual PR
        # stream must never starve other configured routes.
        if self.auxiliary() is not None and now - self.started > 1800:
            return False
        for hint in self.owner.inbox.available(self.owner.cursor, self.owner.held):
            route = self.owner.routes[hint.index]
            if (
                not self.compatible(route)
                or (hint.run, hint.attempt) in self.seen
                or hint.run in self.runs
                or hint.run in {w.job["run_id"] for w in self.workers.values()}
                or hint.run in {job["run_id"] for _, job, _ in self.waiting}
            ):
                continue
            key = (route.repository, hint.head)
            if (
                key in self.sent and self.sent[key] != hint.run
            ) or key in self.published:
                continue
            intent = pr.intent_for(route, hint.head)
            if intent and intent["auto"] is not None:
                continue
            self.check(route, hint.run, hint.head, hint.attempt)
            return True

        if queued_only:
            return False
        for route, row in sorted(self.owner.inbox.heads, key=lambda pair: rank(*pair)):
            if not self.compatible(route) or row["autoMergeRequest"] is not None:
                continue
            head, number = row["headRefOid"], row["number"]
            key = route.repository, head
            identity = route.repository, number, head, row["baseRefOid"]
            if (
                key in self.sent
                or key in self.published
                or self.owner.recheck.get(identity, 0) > now
            ):
                continue
            try:
                run = self.owner.submit(self.state, route, number, head, stream=self)
                if run and (run["id"], run["run_attempt"]) not in self.seen:
                    self.sent[key] = run["id"]
                    self.check(route, run["id"], head, 1)
                elif not run:
                    stamp = time.monotonic()
                    self.published[key] = (route, number, head, stamp, stamp + 5)
            except (BlockingIOError, pilot.CapacityUnavailable):
                self.rescan = time.monotonic() + 5
                return False
            except pilot.GitHubRateLimited:
                raise
            except Exception as exc:
                self.owner.recheck[identity] = now + 180
                self.log(
                    "submission_held",
                    repo=route.repository,
                    pr=number,
                    head=head,
                    reason=type(exc).__name__,
                )
            return True
        self.rescan = now + 20
        return False

    def auxiliary(self):
        for hint in self.owner.inbox.available(self.owner.cursor, self.owner.held):
            if not pilot.is_shared_validation_route(self.owner.routes[hint.index]):
                return hint.index
        return None

    def choose(self):
        from tools.runner_fleet.storage_identity import storage_identity

        from .pool_admission import memory

        credit = 0
        try:
            schedule.pressure()
            for s, row in self.owned().items():
                if (
                    row["phase"] == "cleaning"
                    or (row["details"].get("job_observation") or {}).get("status")
                    == "completed"
                ):
                    # Another already-free slot may begin preflight. Leave the
                    # full charge in place, with no credit for a departing VM.
                    continue
                if row["phase"] in ("isolated", "registered"):
                    try:
                        credit += memory(s, self.workers[s].limit)
                    except FileNotFoundError:
                        continue
            budget = pilot.observe_capacity(rel.STATE, storage_identity)
            return pick(
                self.waiting, self.workers, budget, credit, oldest=self.skipped >= 6
            )
        except pilot.CapacityUnavailable:
            return None

    def launch(self, choice):
        from .pool_dispatch import execute

        index, slot, limit = choice
        route, j, workflow = self.waiting[index]
        require(
            slot not in self.workers and j["id"] not in self.admitted,
            "duplicate worker",
        )
        if pilot.github_rate_limit_delay(
            0, reserve=520 + 130 * (len(self.workers) + 1)
        ):
            raise pilot.GitHubRateLimited("worker reserve")
        spec = slots.plan(self.book.wave, slot, route, workflow, j)
        child = self.ctx.Process(
            target=execute,
            args=(
                self.package,
                route,
                j,
                workflow,
                spec,
                slot,
                self.ctx.Barrier(1),
                self.book,
            ),
        )
        if self.owner.stopping.is_set():
            return
        self.book.publish(spec)
        child.start()
        self.workers[slot] = Worker(child, route, j, workflow, spec, limit)
        self.skipped = self.skipped + 1 if index else 0
        del self.waiting[index]
        self.admitted.add(j["id"])
        self.log(
            "pickup",
            repo=route.repository,
            run=j["run_id"],
            job=j["id"],
            name=j["name"],
            attempt=j["run_attempt"],
            head=j["head_sha"],
            slot=slot,
            limit=limit,
            wave=self.book.wave,
        )

    def retire(self):
        from .pool_dispatch import verify_done

        for slot, w in list(self.workers.items()):
            if w.process.is_alive():
                continue
            j = w.job
            held, again = [], []
            records = refill.take_finished(
                {slot: (w.process, j, w.limit)},
                self.package,
                w.route,
                w.workflow,
                w.spec,
                self.log,
                verify_done,
                state=self.state,
                held=held,
                waiting=again,
                retried=self.retried,
            )
            require(len(records) + len(held) + len(again) == 1, "unresolved worker")
            self.book.clear(w.spec)
            del self.workers[slot]
            if held:
                self.block(
                    w.route,
                    j["run_id"],
                    j["run_attempt"],
                    pilot.CapacityUnavailable("preflight held"),
                )
            elif again and j["run_id"] in self.runs:
                self.admitted.remove(j["id"])
                self.waiting.append((w.route, j, w.workflow))
            self.rescan = 0

    def report(self):
        snapshot = (
            tuple(sorted((s, w.job["id"]) for s, w in self.workers.items())),
            len(self.waiting),
            len(self.runs),
        )
        if snapshot != self.last_report:
            self.last_report = snapshot
            self.log(
                "occupancy",
                slots=dict(snapshot[0]),
                waiting=snapshot[1],
                runs=snapshot[2],
                wave=self.book.wave,
            )

    def prefetch(self):
        # An initial Core run can have nine builds and no small jobs. Look
        # across a bounded number of already queued runs before committing
        # the first slot. Never publish another head during this lookahead.
        until = time.monotonic() + 12
        for _ in range(5):
            ready = [
                r.repository
                for r, j, w in self.waiting
                if schedule.continuous_limit(r, j, w) <= schedule.SMALL_LIMIT
            ]
            if (
                self.owner.stopping.is_set()
                or time.monotonic() >= until
                or (len(ready) >= 4 and len(set(ready)) >= 2)
                or pilot.github_rate_limit_delay(0, reserve=1200)
                or not self.supply(queued_only=True)
            ):
                return

    def loop(self):
        idle_since = None
        while not self.owner.stopping.is_set():
            self.retire()
            self.report()
            if self.waiting and len(self.workers) < 4:
                choice = self.choose()
                if choice:
                    self.launch(choice)
                    idle_since = None
                    continue
                if not self.workers:
                    if idle_since is None:
                        idle_since = time.monotonic()
                    if time.monotonic() - idle_since > 40:
                        raise pilot.CapacityUnavailable("no runnable slot")
            if self.follow() or self.observe_publication():
                continue
            # Gather future work while workers boot, without delaying the
            # launch of a queued job on an available slot.
            if self.rescan <= time.monotonic() and self.needs_work():
                if not pilot.github_rate_limit_delay(0, reserve=1200) and self.supply():
                    continue
            if not (self.workers or self.waiting or self.runs or self.published):
                break
            if self.owner.inbox.next <= time.monotonic():
                try:
                    if not pilot.github_rate_limit_delay(0, reserve=750):
                        self.owner.inbox.sample()
                        self.rescan = 0
                except Exception as exc:
                    self.log("inventory_deferred", reason=type(exc).__name__)
            self.owner.stopping.wait(1)

    def needs_work(self):
        if len(self.runs) + len(self.published) >= 6:
            return False
        if len(self.waiting) < 3 or len(self.workers) < 4:
            return True
        # A deep queue of large builds cannot fill the fourth slot. Discover
        # other authorized work ahead of the next release, even with a backlog.
        small = {
            r.repository
            for r, j, w in self.waiting
            if schedule.continuous_limit(r, j, w) <= pilot.MIXED_MEMORY_LIMIT
        }
        return len(small) < 2

    def run(self, route, jobs, workflow):
        # The coordinator keeps the publisher interlock through every fork,
        # teardown and receipt. Each child also acquires its own native lock.
        with self.state.image_maintenance.locked(exclusive=False, participant="state"):
            self.book.seal(self.package)
            return self.protected_run(route, jobs, workflow)

    def protected_run(self, route, jobs, workflow):
        from .pool_dispatch import wait

        require(
            self.owner.core_done
            and self.owner.tether_done
            and not self.state.active()
            and schedule.ceiling(self.state, self.package) == 4
            and self.package["pool"].get("continuous"),
            "stream not qualified",
        )
        self.composition = root(route)
        self.add(route, jobs, workflow)
        try:
            self.prefetch()
            self.loop()
        finally:
            # Never abandon a worker on SIGTERM, unavailable API or a bad hint.
            processes = [w.process for w in self.workers.values()]
            wait(self.owner, processes, self.log)
            for child in processes:
                child.join()
        self.retire()
        require(
            not self.workers and not self.state.active(), "outstanding rolling claims"
        )
        rel.live_snapshot(self.package, "idle")
        for repo in {repo for repo, head in self.sent}:
            require(
                not inventory(pilot.api, f"/repos/{repo}/actions/runners", "runners"),
                "registration remains",
            )
        self.owner.follow = None
        self.owner.inbox.next = 0
        hint = self.auxiliary()
        if hint is not None:
            self.owner.cursor = hint
            self.owner.turn_for_pr = False
        self.log("drained", jobs=len(self.admitted), wave=self.book.wave)
