"""Fixed root operations for the signed topology. No runtime network provisioning."""

from contextlib import closing
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import sys

BASE = Path(__file__).resolve().parents[2]
SUPPORT = Path("/opt/runspindle-fleet/tools")
PROFILES = {
    7168: "ordinary",
    4608: "medium",
    3072: "light",
    2304: "slim",
    2240: "core-build",
    2944: "core-rust",
    1856: "small",
    1600: "compact",
    3584: "build",
}


def check(ok):
    if not ok:
        raise ValueError("unbound host operation")


def load_helper(package):
    from .pool_transition import authorized, SLOTS
    from tools.runner_fleet import host_helper as helper

    check(authorized(package) and Path(helper.__file__) == BASE / "tools/runner_fleet/host_helper.py")
    # A signed release selects this topology in this short-lived process only.
    # Disallow a competing configuration from legacy global feature flags.
    check(helper.configured_slots() == (0, 1) and helper.existing_slots() == SLOTS)
    helper.configured_slots = lambda: SLOTS
    return helper


def read_claim(ledger, identity):
    # Open the operator-owned database as that operator. No writable root handle.
    user = pwd.getpwnam("standard")
    os.setegid(user.pw_gid)
    try:
        os.seteuid(user.pw_uid)
        with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.row_factory = sqlite3.Row
            (row,) = db.execute(
                "SELECT * FROM resources WHERE id=? AND phase!='destroyed'", (identity,)
            ).fetchall()
            return dict(row) | {"details": json.loads(row["details"])}
    finally:
        os.seteuid(0)
        os.setegid(0)


def profile(row, slot, identity, digest):
    d = row["details"]
    scope = d["serial_claim"]
    limit = d["memory_limit_bytes"]
    check(type(limit) is int and limit % (1 << 20) == 0)
    result = PROFILES.get(limit >> 20)
    check(
        result is not None
        and row["slot"] == scope["slot"] == slot
        and row["id"] == identity
        and row["runner_name"] == "runspindle-fleet-" + identity
        and row["requested_job"] == scope["id"]
        and scope["release"] == digest
        and scope["limit"] == limit
        and d["isolated_direct_pilot"] is True
        and d["direct_batch"] is None
        and (slot < 3 or result in ("slim", "light", "small", "compact", "core-build", "core-rust"))
        and ("guest_swap_mib" in scope) == (result in ("core-build", "core-rust"))
    )
    return result


def bound_profile(row, slot, identity, package):
    # The privileged entry is invoked by pathname under python -IB. It has
    # no package context until main loads the verified release directory.
    from tools.strix_ordinary import release as rel

    selected = profile(row, slot, identity, rel.sha(rel.canonical(package)))
    if selected in ("core-build", "core-rust", "small", "build", "compact"):
        from types import SimpleNamespace
        from tools.strix_ordinary.pool_schedule import continuous_limit
        from tools.strix_ordinary.pool_transition import (
            CORE_BUILD_MIB,
            CORE_RUST_MIB,
            CORE_RUST_DISK_GIB,
            CORE_SWAP_MIB,
            SMALL_MIB,
            COMPACT_MIB,
            BUILD_MIB,
        )

        sizing = package["pool"]["continuous"]
        claim = row["details"]["serial_claim"]
        repo = "newdarwindev/" + row["repository"]
        cfg = package["repos"][repo]
        check(
            sizing["version"] == 3
            and sizing["core_build_mib"] == CORE_BUILD_MIB
            and sizing["core_rust_mib"] == CORE_RUST_MIB
            and sizing["core_rust_disk_gib"] == CORE_RUST_DISK_GIB
            and sizing["core_swap_mib"] == CORE_SWAP_MIB
            and sizing["small_mib"] == SMALL_MIB
            and sizing["compact_mib"] == COMPACT_MIB
            and sizing["build_mib"] == BUILD_MIB
            and continuous_limit(SimpleNamespace(repository=repo), claim, claim["workflow"]) == claim["limit"]
            and (
                selected not in ("core-build", "core-rust")
                or (
                    repo == "newdarwindev/runspindle-core"
                    and type(claim["guest_swap_mib"]) is int
                    and claim["guest_swap_mib"] == CORE_SWAP_MIB
                    and row["details"].get("guest_disk_gib", 24)
                    == (CORE_RUST_DISK_GIB if selected == "core-rust" else 24)
                )
            )
            and claim["repository"] == row["repository"]
            and claim["name"].startswith("validation / ")
            and claim["workflow_id"] == row["details"]["workflow_id"] == cfg["workflow_id"]
            and claim["name"].removeprefix("validation / ") in cfg["workflows"][claim["workflow"]]["jobs"]
            and row["details"]["image_sha256"] == package["image"] == rel.IMAGE
        )
    return selected


def main(args):
    check(
        os.geteuid() == 0
        and sys.flags.isolated
        and sys.flags.dont_write_bytecode
        and BASE.parent == Path("/opt/runspindle-fleet/serial-releases")
    )
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    os.umask(0o077)
    sys.path[:0] = [str(BASE), str(SUPPORT)]
    from tools.strix_ordinary import release as rel, pool_host, witness
    from runner_fleet.image_maintenance import ImageMaintenance

    package = rel.verify()
    helper = pool_host.load_helper(package)
    if args == ["verify-network"]:
        return helper.verify_network()
    check(len(args) in (2, 3) and args[1] in ("0", "1", "2", "3"))
    slot = int(args[1])
    if args[0] == "observe" and len(args) == 2:
        return helper.observe(slot)
    check(len(args) == 3 and args[0] in ("start", "stop") and re.fullmatch("[a-f0-9]{32}", args[2]))
    identity = args[2]
    with ImageMaintenance.production().locked(exclusive=False, participant="host_helper"):
        check(rel.verify() == package)
        row = read_claim(rel.STATE / "fleet.sqlite", identity)
        selected = bound_profile(row, slot, identity, package)
        if args[0] == "start":
            check(row["phase"] == "starting")
            witness.absent(slot)
            helper.verify_network()
            directory = helper.ROOT / "slots" / str(slot)
            check(
                directory.resolve(strict=True) == directory
                and {p.name for p in directory.iterdir()} == {"disk.qcow2", "seed.iso"}
            )
            for file in directory.iterdir():
                info = file.lstat()
                check(
                    stat.S_ISREG(info.st_mode)
                    and info.st_nlink == 1
                    and info.st_uid == rel.STATE.stat().st_uid
                )
            helper.start(slot, identity, profile=selected)
        else:
            check(witness.marker(slot)[0] == identity)
            helper.stop(slot, identity)
            witness.absent(slot)
        return helper.observe(slot)


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:]), sort_keys=True))
