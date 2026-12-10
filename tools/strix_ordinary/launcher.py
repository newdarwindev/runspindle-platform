#!/usr/bin/env python3
"""Run the attested dispatcher with ordinary-only dispatch and sealed-archive readback."""
import hashlib
import hmac
import importlib
from pathlib import Path
import stat
import sys

REVIEWED_SUPPORT = {
    "image_maintenance.py": "3d47bc21d61719fb3d4e3fc03250bba8cfd7e788418de474c7ebf1840f2251ce",
    "ordinary_generation.py": "359d057a07437465a144bcaf04bf0486aa3c31a5a3292e413ce3ed64d68c312e",
}
INSTALLED = Path("/opt/runspindle-fleet/tools/runner_fleet")
CHECKER_SHA256 = "04c324416e087b1439ede79d4ab514f7587a0101d8cb51358e7de8fccbce218f"
PILOT_SHA256 = "00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c"

def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)

def verified(path, checksum, *, root_only=True):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and path == path.resolve(strict=True)
            and not info.st_mode & 0o022 and (not root_only or info.st_uid == 0),
            "unsafe reviewed source path")
    require(hmac.compare_digest(hashlib.sha256(path.read_bytes()).hexdigest(), checksum),
            "reviewed source digest changed")

def main():
    if len(sys.argv) != 4 or sys.argv[1] != "watch":
        raise SystemExit("usage: strix_ordinary_launcher.py watch ATTESTED_CHECKOUT CANONICAL_ROUTES")
    root = Path(sys.argv[2]).resolve(strict=True)
    routes = Path(sys.argv[3]).resolve(strict=True)
    own = Path(__file__).resolve().parent
    # Load this checked-in companion first; the attested dispatcher is a separate checkout.
    sys.path.insert(0, str(own))
    import ordinary_archive_wire
    import ordinary_serial
    pilot = root / "tools" / "strix_pilot.py"
    verified(pilot, PILOT_SHA256, root_only=False)
    for name, digest in REVIEWED_SUPPORT.items():
        verified(INSTALLED / name, digest)
    sys.path.insert(0, str(root))
    pkg = importlib.import_module("tools.runner_fleet")
    require(list(pkg.__path__) == [str(root / "tools" / "runner_fleet")], "unexpected dispatcher package")
    pkg.__path__.append(str(INSTALLED))
    d = importlib.import_module("tools.strix_pilot")
    require(Path(d.__file__) == pilot, "unattested dispatcher was imported")
    require(routes == d.FLEET_STATE / "direct-routes-statusline-20261205.json"
            and routes.is_file(), "noncanonical routes")
    ordinary_serial.wire_serial(d)
    ordinary_archive_wire.wire(d, lambda rid: ordinary_archive_wire.privileged_receipt(rid, CHECKER_SHA256))
    sys.argv[1:] = ["watch", "--routes", str(routes)]
    return d.main()

if __name__ == "__main__":
    raise SystemExit(main())
