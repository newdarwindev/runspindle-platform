"""Restore the signed network with the runner pool drained, even if Deck is up."""

import fcntl
import json
import os
from pathlib import Path
import pwd
import sys

BASE = Path(__file__).resolve().parents[2]
SUPPORT = Path("/opt/runspindle-fleet/tools")


def verify_handoff(previous, candidate):
    """Limit a handoff with live desktops to network startup and its inspection."""
    from tools.strix_ordinary import release as rel

    predecessor = rel.sha(rel.canonical(previous))
    rel.require(
        candidate["network_predecessor"] == candidate["rollback"]["previous_digest"] == predecessor
        and candidate["epoch"] > previous["epoch"]
        and candidate["rollback"]["previous"] == previous["release"],
        "wrong network predecessor",
    )
    # Require changes outside the publication metadata to be explicitly reviewed.
    metadata = {
        "network_predecessor",
        "epoch",
        "release",
        "revision",
        "plan",
        "issued",
        "rollback",
        "transition",
        "selection",
        "recovery",
        "files",
        "host_guests",
    }

    def retained(package):
        return rel.canonical({key: value for key, value in package.items() if key not in metadata})

    rel.require(retained(previous) == retained(candidate), "network handoff changed fleet configuration")
    allowed = {
        f"tools/strix_ordinary/{name}.py" for name in ("pool_network", "witness", "entry", "supervisor")
    }
    old, new = previous["files"], candidate["files"]
    rel.require(
        old.keys() == new.keys() and all(old[k] == new[k] for k in old.keys() - allowed),
        "unrelated code change",
    )
    before, after = previous["host_guests"], candidate["host_guests"]
    units = {name: spec | {"unit": after["units"][name]["unit"]} for name, spec in before["units"].items()}
    rel.require(rel.canonical(before | {"units": units}) == rel.canonical(after), "desktop identity changed")


def network_idle(package):
    """Account for every VM without granting a desktop any runner capacity."""
    from tools.strix_ordinary import host_inventory, release as rel, witness

    desktops = {}
    if "host_guests" in package:
        policy = host_inventory.contract(package)

        def identify(process):
            identity = host_inventory.identify(policy, process)
            rel.require(desktops.setdefault(identity[0], identity) == identity, "desktop changed")
            return identity

        observed = witness.snapshot({}, host_probe=identify)
        rel.require(len(desktops) == observed["host_guest_count"], "incomplete desktop inventory")
    else:
        observed = witness.idle()
    rel.require(not observed["active"], "runner still active")
    # Compare complete process and service identities across network setup.
    # The number of guests alone would miss a restart or replacement.
    return dict(boot=observed["boot"], owners=observed["owners"], desktops=desktops)


def restore(package, helper, observed, rows):
    from tools.strix_ordinary import release as rel

    rel.require(len(observed["owners"]) == len(package["slots"]) == 4, "incomplete slot inventory")
    rel.require(all(row["phase"] == "destroyed" for row in rows), "fleet still occupied")
    for slot, owner in enumerate(observed["owners"]):
        latest = next((row for row in reversed(rows) if row["slot"] == slot), None)
        rel.require(latest and latest["id"] == owner[0], "slot ownership changed")
        name = f"rsvm{slot}"
        if helper.run("ip", "link", "show", name, check=False).returncode == 0:
            (link,) = json.loads(helper.run("ip", "-j", "-d", "link", "show", name).stdout)
            data = link["linkinfo"]["info_data"]
            rel.require(
                link["linkinfo"]["info_kind"] == "tun"
                and data["type"] == "tap"
                and data["user"] == f"runspindle-vm{slot}"
                and "master" not in link
                and data["persist"] is True
                and data["multi_queue"] is False,
                "unowned interface",
            )
    rel.require(rel.verify() == package and network_idle(package) == observed, "startup inventory changed")
    helper.network()
    rel.require(
        helper.verify_network() == {"status": "verified", "network_changed": "false"}
        and network_idle(package) == observed
        and rel.verify() == package,
        "network verification failed",
    )


def startup():
    if not (
        os.geteuid() == 0
        and sys.flags.isolated
        and sys.flags.dont_write_bytecode
        and len(sys.argv) == 1
        and BASE.parent == Path("/opt/runspindle-fleet/serial-releases")
    ):
        raise SystemExit("use the approved network service")
    os.umask(0o077)
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    sys.path[:0] = [str(BASE), str(SUPPORT)]
    from tools.strix_ordinary import release as rel, pool_host
    from runner_fleet.image_maintenance import ImageMaintenance
    from runner_fleet.stage_image import ReadOnlyStagingLedger, verify_generation_writer_custody

    m = ImageMaintenance.production()
    package = rel.verify(startup=True)
    helper = pool_host.load_helper(package)
    with m.locked(exclusive=True, participant="host_helper"), (rel.STATE / "manager.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rel.require(
            os.fstat(lock.fileno()).st_ino == package["ledger"]["manager.lock"][1], "wrong manager lock"
        )
        verify_generation_writer_custody(m)
        observed = network_idle(package)
        operator = pwd.getpwnam("standard")
        os.setegid(operator.pw_gid)
        try:
            os.seteuid(operator.pw_uid)
            rows = ReadOnlyStagingLedger(rel.STATE).all_resources()
        finally:
            os.seteuid(0)
            os.setegid(0)
        restore(package, helper, observed, rows)
        print(
            json.dumps(
                {
                    "release": package["release"],
                    "interfaces": package["slots"],
                    "host_guest_count": len(observed["desktops"]),
                    "status": "verified",
                }
            )
        )


if __name__ == "__main__":
    startup()
