"""Verify root-sealed ordinary runner evidence without weakening directory modes."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

CHECKER = Path("/opt/runspindle-fleet/tools/runner_fleet/ordinary_archive_receipt.py")

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def privileged_receipt(resource, checker_digest):
    require(re.fullmatch(r"[0-9a-f]{32}", resource) is not None, "invalid archive identity")
    f = CHECKER.lstat()
    require(stat.S_ISREG(f.st_mode) and f.st_uid == 0 and not f.st_mode & 0o022
            and CHECKER.resolve(strict=True) == CHECKER
            and hashlib.sha256(CHECKER.read_bytes()).hexdigest() == checker_digest,
            "unreviewed root archive checker")
    result = subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/python3", "-I", str(CHECKER), resource],
                            capture_output=True, text=True, check=True, timeout=30)
    return json.loads(result.stdout)

def verify_record(resource, expected_sha, read_receipt):
    details = resource["details"]
    require(details.get("guest_payload_disposal_complete") is True
            and details.get("retention_custody_verified") is True
            and details.get("image_retained_dependencies_v1") == [], "missing durable disposal proof")
    intent = details["guest_payload_disposal"]
    require(intent.get("serial_sha256") == expected_sha, "wrong serial checksum request")
    target = intent["files"].get("serial.log")
    if target is None:
        require(expected_sha is None, "missing serial identity")
        expected = None
    else:
        require(re.fullmatch(r"[0-9a-f]{64}", expected_sha or "") is not None,
                "missing serial checksum")
        expected = {"identity": target, "sha256": expected_sha}
    require(read_receipt(resource["id"]) == {"resource": resource["id"], "serial": expected},
            "sealed serial does not match durable proof")

def wire(dispatch, read_receipt):
    original_dispose = dispatch.dispose_stopped_payload
    original_seal = dispatch.seal_retained_archive

    def match(resource):
        if resource["details"].get("serial_claim"):
            return True
        repo = "newdarwindev/" + resource["repository"]
        expected = dispatch.ORDINARY_IMAGE_WORKFLOWS.get(repo)
        return expected is not None and resource["details"].get("workflow_id") == expected

    def sealed(backend, resource):
        identity = resource["id"]
        require(re.fullmatch(r"[0-9a-f]{32}", identity) is not None, "invalid archive identity")
        try:
            a = (backend.ROOT / "retained" / identity).lstat()
        except FileNotFoundError:
            return False
        return stat.S_ISDIR(a.st_mode) and a.st_uid == 0 and stat.S_IMODE(a.st_mode) == 0o500

    def dispose(state, resource, slot_path, backend):
        if match(resource) and sealed(backend, resource):
            require(not any(slot_path.iterdir()), "sealed archive has leftover guest payload")
            intent = resource["details"].get("guest_payload_disposal", {})
            verify_record(resource, intent.get("serial_sha256"), read_receipt)
            return
        result = original_dispose(state, resource, slot_path, backend)
        if match(resource):
            row = state.db.execute(
                "SELECT slot, requested_job, phase, details FROM resources WHERE id=?",
                (resource["id"],),
            ).fetchone()
            require(row is not None and tuple(row[:3]) == (
                resource["slot"], resource["requested_job"], "cleaning"
            ), "durable disposal receipt identity changed")
            saved = json.loads(row[3])
            keys = ("guest_payload_disposal", "guest_payload_disposal_complete",
                    "retention_custody_verified", "image_retained_dependencies_v1")
            resource["details"].update({key: saved[key] for key in keys})
        return result

    def seal(helper, backend, resource, expected_serial_sha=None):
        if not match(resource):
            return original_seal(helper, backend, resource, expected_serial_sha)
        if not sealed(backend, resource):
            helper("seal-retained", None, resource["id"])
        verify_record(resource, expected_serial_sha, read_receipt)

    dispatch.dispose_stopped_payload = dispose
    dispatch.seal_retained_archive = seal
