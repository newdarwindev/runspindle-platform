"""One independently verified ordinary claim per slot of the single live coordinator."""

from . import release as rel, pool_refill as refill, pool_schedule as schedule
from .admission import claim_keys
from .release import require
from tools import strix_pilot as pilot


def descriptor(wave, slot, repo, workflow_id, workflow, entry):
    return dict(
        wave=wave,
        maximum=4,
        continuous=slot,
        layout=[entry],
        refill=dict(repository=repo, workflow_id=workflow_id, workflow=workflow),
    )


def plan(wave, slot, route, workflow, job):
    single = refill.contract(route, workflow, [job])
    item = single["layout"][0]
    item["limit"] = schedule.continuous_limit(route, job, workflow)
    require(refill.permitted(slot, item["limit"]), "slot not approved for this profile")
    return descriptor(wave, slot, route.repository, route.workflow_id, workflow, item)


class Book:
    """A single writer publishes a digest before fork, clears it only after release.

    A slot cannot be reassigned while its old row is active. The registry is
    shared only by this coordinator and its workers. A reader never accepts a
    partial update. Compare the immutable plan and both durable claim keys too.
    """

    def __init__(self, context, wave):
        self.wave = wave
        self.cells = context.Array("B", 4 * 32)
        self.receipt = None

    def seal(self, package):
        require(
            self.receipt is None
            and package["pool"].get("continuous")
            and package["image"] == package["pins"]["sha256"] == rel.IMAGE
            and rel.verify() == package,
            "wrong image release",
        )
        self.receipt = pilot.fleet_backend.VerifiedImageReceipt.verify(pilot.ROOT_VALIDATION_IMAGE, rel.IMAGE)
        self.image(pilot.ROOT_VALIDATION_IMAGE, rel.IMAGE)

    def image(self, path, digest):
        receipt = self.receipt
        require(
            type(receipt) is pilot.fleet_backend.VerifiedImageReceipt
            and not receipt.test_only
            and path == pilot.ROOT_VALIDATION_IMAGE
            and digest == rel.IMAGE == receipt.sha256,
            "unbound shared image",
        )
        receipt.check_identity(path)
        return receipt

    @staticmethod
    def index(slot):
        require(type(slot) is int and slot in range(4), "invalid slot")
        return slice(32 * slot, 32 * (slot + 1))

    def read(self, slot):
        return bytes(self.cells[self.index(slot)])

    def publish(self, spec):
        slot = spec["continuous"]
        require(self.wave == spec["wave"] and self.read(slot) == bytes(32), "slot already owned")
        self.cells[self.index(slot)] = bytes.fromhex(rel.sha(rel.canonical(spec)))

    def clear(self, spec):
        slot = spec["continuous"]
        require(self.read(slot).hex() == rel.sha(rel.canonical(spec)), "changed slot ownership")
        self.cells[self.index(slot)] = bytes(32)

    def member(self, guard):
        require(
            guard.package["pool"].get("continuous")
            and guard.ordinary
            and guard.plan == plan(self.wave, guard.slot, guard.route, guard.workflow, guard.job)
            and self.read(guard.slot).hex() == guard.layout_hash,
            "unscheduled worker",
        )

    def rows(self, state, package, digest):
        require(
            package["pool"].get("continuous") and digest == rel.sha(rel.canonical(package)),
            "invalid rolling pool",
        )
        slots = {}
        for r in state.active():
            d = r["details"]
            scope = d["serial_claim"]
            s = r["slot"]
            repo = "newdarwindev/" + r["repository"]
            cfg = package["repos"][repo]
            workflow = scope["workflow"]
            roster = cfg["workflows"][workflow]["jobs"]
            name = scope["name"].removeprefix("validation / ")
            entry = dict(
                job=scope["id"],
                name=scope["name"],
                run=scope["run_id"],
                attempt=scope["attempt"],
                head=scope["head_sha"],
                label=scope["label"],
                limit=scope["limit"],
            )
            spec = descriptor(self.wave, s, repo, cfg["workflow_id"], workflow, entry)
            require(
                s not in slots
                and self.read(s).hex() == scope["layout"] == rel.sha(rel.canonical(spec))
                and scope["slot"] == s
                and scope["wave"] == self.wave
                and scope["release"] == digest
                and r["phase"] in ("reserved", "starting", "isolated", "registered", "cleaning")
                and r["requested_job"] == scope["id"]
                and r["runner_name"] == "runspindle-fleet-" + r["id"]
                and scope["repository"] == r["repository"]
                and scope["run_id"] == d["run_id"]
                and scope["workflow_id"] == cfg["workflow_id"] == d["workflow_id"]
                and name in roster
                and scope["name"] == "validation / " + name
                and scope["label"] == f"runspindle-strix-direct-{scope['run_id']}-{scope['attempt']}-{name}"
                and d["memory_limit_bytes"] == scope["limit"]
                and refill.permitted(s, scope["limit"])
                and d["direct_batch"] is None
                and d["isolated_direct_pilot"] is True
                and d["image_sha256"] == package["image"] == rel.IMAGE,
                "unknown active pool claim",
            )
            (reserved,) = state.db.execute(
                "SELECT id FROM events WHERE resource=? AND kind='reserved'", (r["id"],)
            ).fetchall()
            expected = scope | dict(reservation=reserved[0], resource=r["id"])
            keys = claim_keys(scope, scope["name"], r["repository"])
            original, by_name = (state.get(k) for k in keys)
            if original != expected or by_name != expected:
                from .admission import remaining_keys

                require(
                    type(original) is dict
                    and original == by_name
                    and original.get("resource")
                    and original["resource"] != r["id"]
                    and original.get("id") == r["requested_job"],
                    "unrelated claim index",
                )
                earlier = state.db.execute(
                    "SELECT * FROM resources WHERE repository=? AND requested_job=? AND id!=? ORDER BY created",
                    (r["repository"], r["requested_job"], r["id"]),
                ).fetchall()
                identity = {k: scope[k] for k in ("id", "run_id", "attempt", "workflow_id", "head_sha")}
                keys = remaining_keys(state.db, identity, scope["name"], r["repository"], earlier, package)
                require(
                    all(state.get(k) == expected for k in keys),
                    "unverified active claim",
                )
            slots[s] = r
        return slots


def disk_extra(route, rows):
    # Charge every overlay at the largest size present so that a smaller job
    # never underprices a Platform guest. Count starting workers in preview.
    return max(
        [pilot.guest_disk_plan(route)[1]]
        + [24 * pilot.GIB if r["repository"] == "runspindle-platform" else 0 for r in rows]
    )
