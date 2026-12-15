"""A separate, bounded Strix reservation under the native custody and SQLite locks."""

from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import subprocess
from threading import BrokenBarrierError
import time
import uuid

from tools import strix_pilot as pilot
from . import admission, release as rel, pool_schedule as schedule, cohort
from .pool_transition import CORE_SWAP_MIB
from .witness import STORE
from .release import require

HOST = rel.BASE / "tools/strix_ordinary/pool_host.py"
SWAP_PATH = "/var/lib/strix-build.swap"


def core_swap_command(resource):
    """Fixed cloud-init command for the signed Core profile, inside the disposable overlay."""
    from types import SimpleNamespace

    details = resource["details"]
    claim = details["serial_claim"]
    route = SimpleNamespace(repository="newdarwindev/" + claim["repository"])
    require(
        details["isolated_direct_pilot"] is True
        and details["direct_batch"] is None
        and details["image_sha256"] == rel.IMAGE
        and claim["slot"] == resource["slot"]
        and claim["id"] == resource["requested_job"]
        and claim["repository"] == resource["repository"] == "runspindle-core"
        and type(claim["guest_swap_mib"]) is int
        and claim["guest_swap_mib"] == CORE_SWAP_MIB
        and details["memory_limit_bytes"] == claim["limit"] in schedule.CORE_LIMITS
        and schedule.continuous_limit(route, claim, claim["workflow"]) == claim["limit"]
        and pilot.fleet_backend.resource_guest_disk_gib(resource)
        == (schedule.CORE_RUST_DISK_GIB if claim["limit"] == schedule.CORE_RUST_LIMIT else 24),
        "unbound Core paging request",
    )
    # Use only release constants in root's guest script. Check usable space
    # after growing the Rust root filesystem, before allocating any swap.
    minimum_free_mib = 8704 if claim["limit"] == schedule.CORE_RUST_LIMIT else 4400
    script = f"""import os, shutil, subprocess
from pathlib import Path
path = {SWAP_PATH!r}
size = {CORE_SWAP_MIB} << 20
if len(Path('/proc/swaps').read_text().splitlines()) != 1 or shutil.disk_usage('/').free < size + ({minimum_free_mib} << 20):
    raise RuntimeError('unexpected paging or disk space')
with open(path, 'xb') as stream:
    os.fchmod(stream.fileno(), 0o600)
    os.posix_fallocate(stream.fileno(), 0, size)
subprocess.run(['/sbin/mkswap', path], check=True)
subprocess.run(['/sbin/swapon', path], check=True)
"""
    return ["/usr/bin/python3", "-IB", "-c", script]


def host(command, *args):
    require(command in ("start", "stop", "verify-network", "observe"), "invalid guest operation")
    raw = subprocess.check_output(
        ["/usr/bin/sudo", "-n", "/usr/bin/python3", "-IB", str(HOST), command, *map(str, args)], timeout=100
    )
    row = json.loads(raw)
    require(type(row) is dict, "invalid helper reply")
    return row


def memory(slot, limit):
    group = Path("/sys/fs/cgroup/system.slice") / f"runspindle-vm-{slot}.service"
    require(int((group / "memory.max").read_text()) == limit, "cgroup budget differs")
    data = dict(x.split() for x in (group / "memory.stat").read_text().splitlines())
    return max(0, min(limit, int(data["anon"])))


def reserve(state, guard, job, details):
    # Use the native schema, transaction, durable reference and event API. A
    # V3 reservation has an explicit, already planned slot and no Mac binding.
    from runner_fleet.image_maintenance import ImageMaintenance
    from runner_fleet.ordinary_generation import verify_admission, paths

    require(
        guard.locked
        and state is guard.state
        and guard.worker_proof is not None
        and details["direct_batch"] is None
        and details["workflow_id"] == guard.route.workflow_id
        and details["image_path"] == str(guard.image)
        and details["image_sha256"] == guard.digest
        and details["run_id"] == guard.identity["run_id"]
        and details["memory_limit_bytes"] == guard.limit
        and job["repository"] == guard.repo
        and all(
            job[k] == guard.job[k]
            for k in ("id", "run_id", "run_attempt", "head_sha", "labels", "name", "status")
        )
        and job["status"] == "queued"
        and not job.get("runner_name")
        and not job.get("runner_id"),
        "changed pool reservation",
    )
    with state.transaction():
        require(state.db.in_transaction, "missing native transaction")
        guard.reservation(state)
        maintenance = state.image_maintenance
        image = guard.image
        require(
            type(maintenance) is ImageMaintenance
            and not maintenance.test_only
            and image.resolve(strict=True) == image,
            "wrong custody context",
        )
        root = maintenance.trusted_root / "images"
        if guard.ordinary:
            require(
                paths(root, guard.digest)[0] == image and guard.digest == rel.IMAGE, "changed ordinary image"
            )
            verify_admission(maintenance, state.all_resources(), image, guard.digest)
        else:
            require(
                image.parent == root
                and guard.digest == guard.package["aux_images"][str(guard.route.workflow_id)],
                "unreviewed auxiliary image",
            )
        reference = ImageMaintenance.image_reference(image, guard.digest)
        ident = uuid.uuid4().hex
        name = "runspindle-fleet-" + ident
        now = time.time()
        scope = guard.scope()
        payload = details | dict(
            serial_claim=scope,
            image_reference_v1=reference,
            requested_source={k: job.get(k) for k in ("head_sha", "run_id", "event", "head_branch")},
        )
        state.db.execute(
            "INSERT INTO resources VALUES(?,?,?,?,?,?,?,?,?)",
            (
                ident,
                guard.slot,
                job["repository"],
                job["id"],
                name,
                "reserved",
                now,
                now,
                json.dumps(payload),
            ),
        )
        state._event(ident, "reserved", {"job": job, "slot": guard.slot, "binding": {}})
        (event,) = state.db.execute(
            "SELECT id FROM events WHERE resource=? AND kind='reserved'", (ident,)
        ).fetchall()
        guard.reservation_id = event[0]
        admission.claim_once(state.db, guard.keys, scope | {"reservation": event[0], "resource": ident})
        guard.verify_selected()
        require(time.monotonic() - guard.checked < 30, "stale reservation")
        (result,) = [r for r in state.active() if r["slot"] == guard.slot]
        require(
            result["id"] == ident and result["details"] == payload and result["phase"] == "reserved",
            "reservation readback differs",
        )
    return result


class PoolAdmission(admission.SerialAdmission):
    def __init__(self, route, job, workflow, plan, slot, barrier, book=None):
        super().__init__(route, job, workflow, self.exact, ordinary=pilot.is_shared_validation_route(route))
        require(schedule.authorized(self.package), "pool not selected")
        self.plan = plan
        self.slot = slot
        self.barrier = barrier
        self.locked = False
        self.limit = (
            schedule.continuous_limit(route, job, workflow)
            if book is not None
            else pilot.mixed_job_memory(route, job, workflow)
            if self.ordinary
            else pilot.STANDARD_GUEST_MEMORY_LIMIT
        )
        layout = plan["layout"]
        self.layout_hash = rel.sha(rel.canonical(plan))
        self.book = book
        if "continuous" in plan or book is not None:
            from .pool_slots import Book

            require(type(book) is Book and "refill" in plan, "unbound rolling slot")
            book.member(self)
        if "refill" in plan:
            from . import pool_refill

            pool_refill.member(self)
            return
        require(
            type(slot) is int
            and 0 <= slot < len(layout)
            and type(plan["maximum"]) is int
            and 1 <= len(layout) <= plan["maximum"] <= 4
            and [x["slot"] for x in layout] == list(range(len(layout)))
            and len({x["job"] for x in layout}) == len({x["label"] for x in layout}) == len(layout)
            and layout[slot]
            == dict(slot=slot, job=job["id"], name=job["name"], limit=self.limit, label=job["labels"][0])
            and (slot < 3 or self.limit <= pilot.MIXED_MEMORY_LIMIT)
            and (self.ordinary or len(layout) == 1),
            "changed capacity plan",
        )

    def scope(self):
        scope = super().scope() | dict(
            slot=self.slot, wave=self.plan["wave"], limit=self.limit, layout=self.layout_hash
        )
        if self.limit in schedule.CORE_LIMITS:
            scope["guest_swap_mib"] = CORE_SWAP_MIB
        return scope

    def disk_plan(self):
        if self.limit == schedule.CORE_RUST_LIMIT:
            size = schedule.CORE_RUST_DISK_GIB
            return size, (size - pilot.fleet_backend.GUEST_DISK_GIB) * pilot.GIB
        return pilot.guest_disk_plan(self.route)

    def guest_readback(self, machine, resource, pins):
        if self.limit in schedule.CORE_LIMITS:
            # cloud-init's boot-finished marker alone cannot prove swapon succeeded.
            response = machine.ssh(resource, "cat /proc/swaps\n", timeout=30)
            rows = response.stdout.splitlines()
            require(
                len(rows) == 2 and rows[1].split()[:3] == [SWAP_PATH, "file", str(CORE_SWAP_MIB * 1024 - 4)],
                "Core guest paging differs",
            )
        return super().guest_readback(machine, resource, pins)

    def state_type(self, base):
        require(
            schedule.authorized(self.package) and self.package["slots"][self.slot] == self.slot,
            "unapproved capacity selection",
        )
        guard = self

        class PoolState(base):
            def reserve(self, job, *, details):
                return reserve(self, guard, job, details)

        return PoolState

    def lifetime(self, state):
        return state.image_maintenance.locked(exclusive=False, participant="state")

    def acquire(self, stack, runners_path=None):
        from .supervisor import log

        deadline = time.monotonic() + 240
        pressure_until = None
        while True:
            try:
                # Boot is serialized. A preceding boot can briefly raise PSI
                # while the next worker is waiting for the manager. Do not
                # consume a claim, or hold the manager lock, during that wait.
                with ExitStack() as pending:
                    pending.enter_context(self.state.lock())
                    schedule.pressure()
                    if runners_path is not None:
                        require(
                            runners_path == f"/repos/{self.route.repository}/actions/runners",
                            "unexpected runner endpoint",
                        )
                        # While a peer finishes teardown or enrolls, yield the
                        # manager to the other repositories. Repeat every
                        # ownership and assignment check on reacquisition.
                        live = self.peers()
                        if any(
                            r["phase"] == "cleaning"
                            or (r["details"].get("job_observation") or {}).get("status") == "completed"
                            for r in live.values()
                        ):
                            raise BlockingIOError("waiting for physical teardown")
                        with pilot.repository_registration(
                            self.state, rel.STATE, self.route, runners_path, nonblocking=True
                        ):
                            pilot.verify_owned_runners(
                                list(self.peers().values()), self.route.repository, runners_path
                            )
                    stack.enter_context(pending.pop_all())
                    break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise pilot.CapacityUnavailable("admission lock busy") from None
                time.sleep(0.25)
            except pilot.CapacityUnavailable:
                now = time.monotonic()
                if pressure_until is None:
                    pressure_until = min(deadline, now + 40)
                    log("pressure_wait", repo=self.route.repository, job=self.job["id"], slot=self.slot)
                if now >= pressure_until:
                    raise
                time.sleep(min(2, pressure_until - now))
        self.locked = True
        stack.callback(setattr, self, "locked", False)

    def peers(self):
        result = {}
        from . import pool_refill

        if self.book is not None:
            self.book.member(self)
            return self.book.rows(self.state, self.package, self.release_sha)

        for r in self.state.active():
            d = r["details"]
            scope = d["serial_claim"]
            s = r["slot"]
            require(
                type(s) is int
                and 0 <= s < (4 if "refill" in self.plan else len(self.plan["layout"]))
                and s not in result
                and r["phase"] in ("reserved", "starting", "isolated", "registered", "cleaning")
                and r["repository"] == self.repo
                and scope["release"] == self.release_sha
                and scope["wave"] == self.plan["wave"]
                and scope["layout"] == self.layout_hash
                and scope["workflow"] == self.workflow
                and scope["workflow_id"] == d["workflow_id"] == self.route.workflow_id
                and scope["run_id"] == d["run_id"]
                and scope["slot"] == s
                and scope["limit"] == d["memory_limit_bytes"]
                and scope["id"] == r["requested_job"]
                and (
                    pool_refill.peer(self.plan, scope)
                    if "refill" in self.plan
                    else scope["run_id"] == self.identity["run_id"]
                    and scope["attempt"] == self.identity["attempt"]
                    and scope["head_sha"] == self.identity["head_sha"]
                    and self.plan["layout"][s]
                    == dict(
                        slot=s,
                        job=scope["id"],
                        label=scope["label"],
                        name=scope["name"],
                        limit=scope["limit"],
                    )
                ),
                "unexpected active guest",
            )
            result[s] = r
        return result

    def exact(self, route, job, workflow):
        if self.keys != admission.claim_keys(self.identity, job["name"], self.repo):
            from .pool_recovery import unassigned

            fresh = pilot.api("GET", f"/repos/{route.repository}/actions/jobs/{job['id']}")
            unassigned(fresh, self.scope())
        peers = {
            r["requested_job"]: r
            for s, r in self.peers().items()
            if s != self.slot and r["repository"] == self.repo and r["details"]["run_id"] == job["run_id"]
        }
        if self.book is not None and self.ordinary and pilot.POOL_BUDGET is not None:
            from .pool_quota import fresh_reads

            with fresh_reads(pilot.api, route, job) as read:
                cohort.live_job(read, route, job, workflow, self.package, peers=peers)
        else:
            cohort.live_job(pilot.api, route, job, workflow, self.package, peers=peers)

    def check_peer(self, row, current, slot):
        start = rel.parse(rel.read(STORE / (row["id"] + ".start.json")))
        scope = row["details"]["serial_claim"]
        require(
            start["owner"] == current["owners"][slot]
            and start["slot"] == slot
            and start["job"] == row["requested_job"]
            and start["generation"] == scope["generation"]
            and current["active"][str(slot)] == [start["pid"], start["invocation"]]
            and current["boot"] == start["boot"]
            and start["resource"] == row["id"],
            "peer receipt differs",
        )

    def check_idle(self, state):
        require(
            state is self.state
            and self.locked
            and schedule.ceiling(state, self.package) == self.plan["maximum"],
            "capacity authorization changed",
        )
        self.check_prior(state)
        require(
            rel.sha(rel.canonical(self.plan)) == self.layout_hash, "capacity plan changed before reservation"
        )
        live = self.peers()
        maximum = 4 if self.book is not None else min(4, len(self.plan["layout"]))
        require(self.slot not in live and len(live) < maximum, "slot occupied")
        if any(
            r["phase"] == "cleaning"
            or (r["details"].get("job_observation") or {}).get("status") == "completed"
            for r in live.values()
        ):
            raise pilot.CapacityUnavailable("peer releasing its slot")
        try:
            snap = rel.live_snapshot(self.package, "peers", *(f"{s}={r['id']}" for s, r in live.items()))
            self.check_slots(state, snap, live)
            self.budget = self.assess(live)
        except (subprocess.CalledProcessError, FileNotFoundError) as exc:
            # A peer may stop between the ledger read and the independent
            # PID snapshot. Roll back and re-do the entire admission once.
            if live and any(
                not (Path("/sys/fs/cgroup/system.slice") / f"runspindle-vm-{s}.service").exists()
                for s in live
            ):
                raise pilot.CapacityUnavailable("peer stopped during snapshot") from exc
            raise

    def assess(self, live):
        from tools.runner_fleet.storage_identity import storage_identity

        schedule.pressure()
        credit = sum(memory(s, r["details"]["memory_limit_bytes"]) for s, r in live.items())
        budget = pilot.observe_capacity(rel.STATE, storage_identity)
        if "refill" in self.plan:
            from . import pool_refill

            pool_refill.member(self)
            limits = [self.limit] + [r["details"]["memory_limit_bytes"] for r in live.values()]
        else:
            limits = [x["limit"] for x in self.plan["layout"]]
        from .pool_slots import disk_extra

        disk = schedule.require_budget(budget, limits, disk_extra(self.route, live.values()), credit)
        return budget, disk, set(live)

    def observe_vm(self, phase, resource):
        require(
            resource["slot"] == self.slot
            and resource["details"]["serial_claim"] == self.scope()
            and self.reservation_id,
            "missing bounded claim",
        )
        result = rel.observe(
            phase,
            resource["id"],
            self.generation,
            self.identity["id"],
            self.identity["attempt"],
            self.identity["run_id"],
            self.reservation_id,
            self.slot,
        )
        require(
            result["slot"] == self.slot and result["resource"] == resource["id"], "observation slot drift"
        )
        if phase == "start":
            memory(self.slot, self.limit)
        return result

    def helper(self, original):
        def operate(command, *args):
            if command == "seal-retained":
                return original(command, *args)
            return host(command, *args)

        return operate

    @contextmanager
    def registration(self, path):
        with pilot.repository_registration(self.state, rel.STATE, self.route, path):
            yield
        # Listeners remain offline until registration is durable. Revalidate the
        # live source and exact assignment independently after this bounded wait.
        try:
            self.barrier.wait(timeout=180)
        except BrokenBarrierError:
            # Synchronization optimizes load only. No peer can authorize this job.
            pass

    def revalidate(self, resource):
        require(self.peers()[self.slot]["id"] == resource["id"], "changed VM claim")
        memory(self.slot, self.limit)
        super().revalidate(resource)

    def verify_removed(self, path, resource):
        with pilot.repository_registration(self.state, rel.STATE, self.route, path):
            current = pilot.inventory(pilot.api, path, "runners")
            require(
                all(
                    r["name"] != resource["runner_name"] and r["id"] != resource["details"].get("runner_id")
                    for r in current
                ),
                "registration remains",
            )
            pilot.verify_owned_runners(list(self.peers().values()), self.route.repository, path)
