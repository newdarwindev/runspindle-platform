"""One-way qualification for a fresh, write-once ordinary image namespace.

This does not migrate, audit or release a historical resource. Archive and
prune callers still use their full legacy custody verifier.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Any

from .image_maintenance import ImageMaintenance, ImageMaintenanceError, _stamp, _trusted_parent

NAMESPACE = "ordinary-generation-v1"
VERSION = 1
DIGEST = re.compile(r"[a-f0-9]{64}")

def canonical(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()

def paths(images: Path, sha256: str) -> tuple[Path, Path, Path]:
    if not isinstance(sha256, str) or not DIGEST.fullmatch(sha256):
        raise ImageMaintenanceError("ordinary generation has an invalid image digest")
    directory = images / NAMESPACE / f"sha256-{sha256}"
    return (directory / f"sha256-{sha256}.qcow2", directory / f"sha256-{sha256}.manifest.json",
            directory / "qualification.json")

def directory_identity(m: ImageMaintenance, directory: Path) -> list[int]:
    _trusted_parent(directory, m.trusted_root, m.owner_uid, include_ancestors=not m.test_only)
    st = directory.lstat()
    if st.st_gid != m.group_gid or stat.S_IMODE(st.st_mode) != 0o750:
        raise ImageMaintenanceError("ordinary generation directory custody differs")
    return [st.st_dev, st.st_ino, st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)]

def namespace_use(value: Any) -> bool:
    if isinstance(value, dict):
        return any(namespace_use(k) or namespace_use(v) for k, v in value.items())
    if isinstance(value, list):
        return any(namespace_use(v) for v in value)
    if isinstance(value, str):
        # Refuse a legacy record that mentions this namespace at all, including
        # a pre-existing relative path, a dangling path or a recorded backing.
        return NAMESPACE in value
    return False

def row_identity(row: dict[str, Any]) -> tuple[str, float]:
    identity, created = row.get("id"), row.get("created")
    if (not isinstance(identity, str) or not identity or type(created) not in (float, int)
            or not math.isfinite(created) or created <= 0 or not isinstance(row.get("details"), dict)
            or not isinstance(row.get("phase"), str)):
        raise ImageMaintenanceError("ordinary generation cannot classify a malformed resource")
    return identity, float(created)

def _snapshot(rows: list[dict[str, Any]]) -> str:
    seen: set[str] = set()
    identities: list[tuple[str, float]] = []
    for row in rows:
        identity, created = row_identity(row)
        if identity in seen or row["phase"] != "destroyed" or namespace_use(row):
            raise ImageMaintenanceError("legacy cohort is not stopped and namespace-disjoint")
        seen.add(identity)
        identities.append((identity, created))
    return hashlib.sha256(canonical(sorted(identities))).hexdigest()

def freeze_legacy(rows: list[dict[str, Any]]) -> dict[str, Any]:
    digest = _snapshot(rows)
    return {"count": len(rows), "created_through": max((row_identity(row)[1] for row in rows), default=0),
            "identity_sha256": digest}

def _cohorts(rows: list[dict[str, Any]], baseline: Any) -> list[dict[str, Any]]:
    if (not isinstance(baseline, dict)
            or set(baseline) != {"count", "created_through", "identity_sha256"}
            or type(baseline["count"]) is not int or baseline["count"] < 0
            or type(baseline["created_through"]) not in (int, float)
            or not math.isfinite(baseline["created_through"]) or baseline["created_through"] < 0
            or not isinstance(baseline["identity_sha256"], str)
            or not DIGEST.fullmatch(baseline["identity_sha256"])):
        raise ImageMaintenanceError("ordinary generation legacy boundary is invalid")
    older, newer, ids = [], [], set()
    for row in rows:
        identity, created = row_identity(row)
        if identity in ids:
            raise ImageMaintenanceError("ordinary generation ledger identities are not unique")
        ids.add(identity)
        (older if created <= baseline["created_through"] else newer).append(row)
    if len(older) != baseline["count"] or _snapshot(older) != baseline["identity_sha256"]:
        raise ImageMaintenanceError("ordinary generation historical boundary changed")
    return newer

def _bundle_file(m: ImageMaintenance, path: Path, *, read: bool) -> tuple[list[int], bytes]:
    mode = 0o444 if m.test_only else 0o440
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        stamp = _stamp(info)
        if (not stat.S_ISREG(info.st_mode) or info.st_size <= 0 or info.st_nlink != 1
                or info.st_uid != m.owner_uid or info.st_gid != m.group_gid
                or stat.S_IMODE(info.st_mode) != mode
                or (not m.test_only and not m.immutable_file(path, m.owner_uid, mode=mode))):
            raise ImageMaintenanceError("ordinary generation artifact is not sealed")
        raw = stream.read(65537) if read else b""
        if len(raw) > 65536 or (read and len(raw) != info.st_size):
            raise ImageMaintenanceError("ordinary generation receipt length differs")
        if stamp != _stamp(os.fstat(stream.fileno())) or stamp != _stamp(path.lstat()):
            raise ImageMaintenanceError("ordinary generation artifact changed")
        return list(stamp), raw

def certificate(m: ImageMaintenance, image: Path, manifest: Path, sha256: str,
                baseline: dict[str, Any]) -> dict[str, Any]:
    image_id, _ = _bundle_file(m, image, read=False)
    manifest_id, manifest_raw = _bundle_file(m, manifest, read=True)
    return {"version": VERSION, "namespace": NAMESPACE, "image_sha256": sha256,
            "directory_identity": directory_identity(m, image.parent),
            "custody_lock": m.held_policy()["lock_identity"],
            "writer_policy_sha256": hashlib.sha256(canonical(m.held_policy())).hexdigest(),
            "legacy_boundary": baseline, "image_identity": image_id,
            "manifest_identity": manifest_id, "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest()}

def verify_bundle(m: ImageMaintenance, image: Path, sha256: str) -> dict[str, Any]:
    exact_image, manifest, receipt = paths(m.lock_path.parent, sha256)
    if image != exact_image:
        raise ImageMaintenanceError("ordinary image is outside the exact generation path")
    try:
        directory_identity(m, image.parent)
        _, raw = _bundle_file(m, receipt, read=True)
        value = json.loads(raw)
        if not isinstance(value, dict) or type(value.get("version")) is not int:
            raise ImageMaintenanceError("ordinary generation receipt is malformed")
        expected = certificate(m, exact_image, manifest, sha256, value.get("legacy_boundary"))
        if canonical(value) != canonical(expected):
            raise ImageMaintenanceError("ordinary generation receipt no longer matches custody")
        return value["legacy_boundary"]
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise ImageMaintenanceError("ordinary generation qualification is unavailable") from error

def verify_admission(m: ImageMaintenance, rows: list[dict[str, Any]], image: Path, sha256: str) -> None:
    baseline = verify_bundle(m, image, sha256)
    current = _cohorts(rows, baseline)
    # Never infer absence of dependencies from a destroyed flag for current
    # records. The existing verifier still owns all active/new references.
    m.verify_references(current, image, sha256, forbid_target=False)
