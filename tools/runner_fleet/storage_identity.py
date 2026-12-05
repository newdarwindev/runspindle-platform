"""Verify the dedicated fleet volume before admitting runner guest storage.

Adapted from registered_probe.storage_identity at support revision
45bb4dea6f0412a20bb04a6837e39f0d665d7e36.
"""

import json
import os
from pathlib import Path
import shutil
import stat

from runner_fleet.backend import ROOT, execute
from runner_fleet.single_probe import STATE_DIRECTORY

FLEET_LV = Path("/dev/pve/runspindle-fleet-capacity-20261115")


def storage_identity(directory: Path) -> dict[str, int]:
    if directory != STATE_DIRECTORY:
        raise ValueError("Unexpected snapshot destination")
    device = FLEET_LV.stat()
    if not stat.S_ISBLK(device.st_mode):
        raise ValueError("Expected fleet block device missing")
    expected = f"{os.major(device.st_rdev)}:{os.minor(device.st_rdev)}"
    result = {}
    for name, path in [
        ("state", directory),
        ("fleet", ROOT),
        ("slots", ROOT / "slots"),
        ("retained", ROOT / "retained"),
    ]:
        if path.resolve(strict=True) != path or path.stat().st_dev != device.st_rdev:
            raise ValueError("Unexpected fleet storage device")
        mounts = json.loads(execute(
            ["findmnt", "-J", "-T", str(path), "-o", "SOURCE,FSTYPE,MAJ:MIN"], timeout=20,
        ).stdout)["filesystems"]
        if len(mounts) != 1 or mounts[0]["fstype"] != "ext4" or mounts[0]["maj:min"] != expected:
            raise ValueError("Unexpected fleet mount identity")
        source = mounts[0]["source"].split("[", 1)[0]
        if Path(source).resolve(strict=True) != FLEET_LV.resolve(strict=True):
            raise ValueError("Mount source is not approved fleet LV")
        result[name] = shutil.disk_usage(path).free
    rows = json.loads(execute(
        ["sudo", "-n", "lvs", "--reportformat", "json", "-o", "vg_name,lv_name,pool_lv", str(FLEET_LV)],
        timeout=20,
    ).stdout)["report"][0]["lv"]
    if rows != [{"vg_name": "pve", "lv_name": "runspindle-fleet-capacity-20261115", "pool_lv": "data"}]:
        raise ValueError("Unexpected fleet backing pool")
    return result
