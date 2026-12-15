"""Version 3 admission. Physical slots are distinct from a proven concurrency limit."""

from dataclasses import dataclass
from tools.runner_fleet import custody_transition as v2
from .release import require, canonical, sha

SCOPE = "strix-ordinary-pool"
SLOTS = (0, 1, 2, 3)
HELPER = "d110da7d8c385d5c0088adf04f2479694c833e17f6e304f3312caa37255e2fa2"
CORE_BUILD_MIB = 6400
SMALL_MIB = 1856
COMPACT_MIB = 1600
BUILD_MIB = 3584
PRESERVED = "image_sha256 image_identity manifest_sha256 manifest_identity directory_identity custody_lock legacy_boundary".split()


def policy(qualified, refill=None, *, continuous=False):
    require(v2.digest(qualified), "missing serialized qualification")
    result = dict(
        scope=SCOPE,
        slots=list(SLOTS),
        trial=2,
        increase=1,
        maximum=4,
        helper=HELPER,
        fleet_limit_mib=21504,
        host_reserve_mib=2048,
        qualified=qualified,
    )
    if refill is not None:
        require(
            type(refill) is dict
            and set(refill) == {"release", "trials"}
            and all(v2.digest(value) for value in refill.values()),
            "missing original capacity trials",
        )
        result["refill"] = dict(refill)
    if continuous:
        require(continuous is True and refill, "unqualified rolling slots")
        result["continuous"] = dict(
            version=2,
            slots=4,
            runs=6,
            ordinary=True,
            core_build_mib=CORE_BUILD_MIB,
            small_mib=SMALL_MIB,
            compact_mib=COMPACT_MIB,
            build_mib=BUILD_MIB,
        )
    return result


def authorized(package):
    if "pool" not in package:
        require(package["slots"] == [0], "serial slot selection changed")
        return False
    config = package["pool"]
    require(
        canonical(package["slots"]) == canonical(list(SLOTS))
        and canonical(config)
        == canonical(policy(config["qualified"], config.get("refill"), continuous="continuous" in config))
        and package["files"]["tools/runner_fleet/host_helper.py"] == HELPER
        and package["transition"]["scope"] == SCOPE
        and package["transition"]["version"] == 3
        and package["transition"]["pool_sha256"] == sha(canonical(config)),
        "unapproved worker topology",
    )
    return True


@dataclass(frozen=True)
class Admission:
    epoch: int
    record: str
    job: tuple
    capacity: bytes


def verify_worker_transition(selection, raw, receipt, observed, job):
    require(
        type(selection) is v2.ReviewedSelection
        and v2.integer(selection.epoch, 1)
        and all(v2.digest(v) for k, v in vars(selection).items() if k != "epoch")
        and sha(raw) == selection.record_sha256
        and sha(receipt) == selection.legacy_receipt_sha256,
        "unbound selection",
    )
    record = v2.parse(raw, "pool_record")
    legacy = v2.parse(receipt, "legacy_record")
    v2._legacy(legacy)
    policy_bytes = canonical(observed["pool"])
    config = observed["pool"]
    require(
        policy_bytes
        == canonical(policy(config["qualified"], config.get("refill"), continuous="continuous" in config)),
        "pool policy changed",
    )
    expected = {
        "scope": SCOPE,
        "version": 3,
        "epoch": selection.epoch,
        "pool_sha256": sha(policy_bytes),
        "predecessor": dict(
            receipt_sha256=selection.legacy_receipt_sha256,
            dispatcher_sha256=selection.legacy_dispatcher_sha256,
            writer_policy_sha256=legacy["writer_policy_sha256"],
        ),
        "candidate": dict(
            dispatcher_sha256=selection.dispatcher_sha256,
            verifier_sha256=selection.verifier_sha256,
            writer_policy_sha256=selection.writer_policy_sha256,
        ),
        "preserved": {k: legacy[k] for k in PRESERVED},
    }
    require(
        selection.dispatcher_sha256 != selection.legacy_dispatcher_sha256
        and canonical(record) == canonical(expected),
        "pool transition mismatch",
    )
    expected.pop("version")
    expected.pop("pool_sha256")
    image = legacy["image_sha256"]
    expected.update(
        image_path=f"/var/lib/runspindle-fleet/images/ordinary-generation-v1/sha256-{image}/sha256-{image}.qcow2",
        pool=observed["pool"],
    )
    require(canonical(observed) == canonical(expected), "custody drift")
    v2.keys(job, "id run_id attempt workflow_id head_sha", "pool_job")
    require(
        all(v2.integer(job[k], 1) for k in ("id", "run_id", "attempt", "workflow_id"))
        and type(job["head_sha"]) is str
        and v2.SHA.fullmatch(job["head_sha"]),
        "invalid pool job",
    )
    return Admission(selection.epoch, selection.record_sha256, tuple(sorted(job.items())), policy_bytes)


def verify_reservation_transition(proof, *args):
    fresh = verify_worker_transition(*args)
    require(type(proof) is Admission and proof == fresh, "pool reservation changed")
    return fresh
