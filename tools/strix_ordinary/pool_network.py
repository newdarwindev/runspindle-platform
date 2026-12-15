"""Restore only the signed fixed topology during an offline system service start."""

import fcntl
import json
import os
from pathlib import Path
import pwd
import sys

BASE = Path(__file__).resolve().parents[2]
SUPPORT = Path("/opt/runspindle-fleet/tools")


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
    from tools.strix_ordinary import release as rel, pool_host, witness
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
        observed = witness.idle()
        operator = pwd.getpwnam("standard")
        os.setegid(operator.pw_gid)
        try:
            os.seteuid(operator.pw_uid)
            rows = ReadOnlyStagingLedger(rel.STATE).all_resources()
            rel.require(all(row["phase"] == "destroyed" for row in rows), "fleet still occupied")
        finally:
            os.seteuid(0)
            os.setegid(0)
        for slot, owner in enumerate(observed["owners"]):
            latest = next(row for row in reversed(rows) if row["slot"] == slot)
            rel.require(latest["id"] == owner[0], "slot ownership changed")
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
        rel.require(rel.verify() == package, "selection changed")
        helper.network()
        rel.require(
            helper.verify_network() == {"status": "verified", "network_changed": "false"}
            and witness.idle()["owners"] == observed["owners"],
            "network verification failed",
        )
        print(json.dumps(dict(release=package["release"], interfaces=package["slots"], status="verified")))


if __name__ == "__main__":
    startup()
