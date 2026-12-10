"""Read-only authorization preflight for a candidate ordinary Strix dispatcher."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import socket
import sys


HOST = "kali-strix1"
INSTALLED = Path("/opt/runspindle-fleet/tools")
HEX_256 = re.compile(r"[a-f0-9]{64}")


class PreflightRejected(ValueError):
    """An exact prerequisite did not verify."""


def check_readiness(
    dispatcher, expected_dispatcher, image_sha, maintenance, ledger,
    *, get_paths, hash_file, verify_admission,
):
    if not HEX_256.fullmatch(expected_dispatcher) or not HEX_256.fullmatch(image_sha):
        raise PreflightRejected("digest_invalid")
    dispatcher = Path(dispatcher)
    if not dispatcher.is_absolute() or dispatcher.resolve(strict=True) != dispatcher:
        raise PreflightRejected("dispatcher_path_not_canonical")
    if hash_file(dispatcher) != expected_dispatcher:
        raise PreflightRejected("dispatcher_bytes_differ")
    image, _, _ = get_paths(maintenance.lock_path.parent, image_sha)
    with maintenance.locked(
        exclusive=False, participant="dispatcher", participant_path=dispatcher,
    ):
        verify_admission(maintenance, ledger.all_resources(), image, image_sha)
        if hash_file(image) != image_sha:
            raise PreflightRejected("image_bytes_differ")
        if hash_file(dispatcher) != expected_dispatcher:
            raise PreflightRejected("dispatcher_changed_during_check")
        verify_admission(maintenance, ledger.all_resources(), image, image_sha)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dispatcher", required=True, type=Path)
    parser.add_argument("--dispatcher-sha256", required=True)
    parser.add_argument("--image-sha256", required=True)
    args = parser.parse_args(argv)
    if socket.gethostname().split(".", 1)[0] != HOST:
        print(json.dumps({"eligible": False, "reason": "wrong_host"}))
        return 1
    sys.path.insert(0, str(INSTALLED))
    try:
        from runner_fleet.image_maintenance import (
            ImageMaintenance, ImageMaintenanceError, sha256_file,
        )
        from runner_fleet.ordinary_generation import paths, verify_admission
        from runner_fleet.stage_image import ReadOnlyStagingLedger
    except ImportError:
        print(json.dumps({"eligible": False, "reason": "installed_verifier_unavailable"}))
        return 1
    try:
        check_readiness(
            args.dispatcher, args.dispatcher_sha256, args.image_sha256,
            ImageMaintenance.production(),
            ReadOnlyStagingLedger(Path.home() / ".local/state/runspindle-fleet"),
            get_paths=paths, hash_file=sha256_file, verify_admission=verify_admission,
        )
    except PreflightRejected as error:
        print(json.dumps({"eligible": False, "reason": str(error)}))
        return 1
    except ImageMaintenanceError as error:
        reason = (
            "dispatcher_not_attested" if str(error) == "dispatcher source is not attested"
            else "image_custody_unverified"
        )
        print(json.dumps({"eligible": False, "reason": reason}))
        return 1
    except (OSError, RuntimeError, ValueError) as error:
        print(json.dumps({
            "eligible": False, "reason": "preflight_unverified",
            "error_type": type(error).__name__,
        }))
        return 1
    print(json.dumps({"eligible": True, "scope": "custody_read_only_no_runner_action"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
