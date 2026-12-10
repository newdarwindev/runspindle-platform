"""Stage one independently pinned Strix image under shared custody.

This is the only supported path from the protected standalone donor to a
digest-addressed ordinary validation image. It never replaces a destination.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .image_maintenance import ImageMaintenance, ImageMaintenanceError, _trusted_parent, sha256_file
from .state import State, _validate_schema
from . import ordinary_generation as generation

ROOT = Path("/var/lib/runspindle-fleet")
VAULT = Path("/srv/runspindle-capacity-20261115/validation-images")
DONOR = VAULT / "candidate-45811b5b28f5.qcow2"
DONOR_MANIFEST = VAULT / "candidate-45811b5b28f5.manifest.json"
DONOR_MODE = 0o440
LEDGER = Path("/home/standard/.local/state/runspindle-fleet")
DONOR_SHA256 = "a5db32338fd6721c53e5b5078d82220c4186181a25da28b6aee726787f632cd0"
PINNED_DONOR_PINS = {
    "sha256": DONOR_SHA256,
    "controller_sha256": "0fef20a99b8a7c21c9f0cf6d3ebfcd87bfe76d481d167db83c23ef3322ac89d0",
    "recipe_sha256": "0fa21327ff73e2aade11eceea18dfc5bd54d9a14f78a5d4a50c74316081555d4",
    "tool_closure_sha256": "809d24f076692a9ae1309dcae2386689fdaa83b1bf495bf996c9077f438783ea",
    "quality_closure_sha256": "3b919750776dc130a3ae18d1026583c206a7166bc7c3877674e4ff3b69016a89",
    "rust_closure_sha256": "d2ddeab3255cd69d082502259083d0a3fa9cf72b53601af90046e4d40cd90eff",
    "builder_archive_sha256": "9e872bae015df2787ef50be0a1fcd5d96b0f3f2a2f5b11414ef388f1dd61527c",
    "source_sha": "45811b5b28f5e2777d3caec22f3af2a423520dba",
}
STAGING_RESERVE_BYTES = 30 * 1024**3


def pool_headroom_bytes() -> int:
    result = subprocess.check_output(
        [
            "lvs", "--reportformat", "json", "--units", "b", "--nosuffix",
            "-o", "lv_size,data_percent,metadata_percent", "pve/data",
        ],
        text=True,
    )
    row, = json.loads(result)["report"][0]["lv"]
    try:
        used = float(row["data_percent"])
        metadata = float(row["metadata_percent"])
        size = int(row["lv_size"])
    except (KeyError, TypeError, ValueError) as error:
        raise ImageMaintenanceError("live thin-pool counters are missing") from error
    if size <= 0 or not 0 <= used < 100 or not 0 <= metadata < 80:
        raise ImageMaintenanceError("thin-pool headroom observation is invalid")
    return int(size * (1 - used / 100))


def require_stage_headroom(images_dir: Path, source_bytes: int, *,
                           filesystem_free: int, thin_pool_free: int,
                           reserve_bytes: int = STAGING_RESERVE_BYTES) -> dict[str, int]:
    required = source_bytes + reserve_bytes
    if min(filesystem_free, thin_pool_free) < required:
        raise ImageMaintenanceError("image staging would breach filesystem or thin-pool reserve")
    return {"required_bytes": required, "filesystem_free_bytes": filesystem_free,
            "thin_pool_free_bytes": thin_pool_free}


def verify_production_inputs(source: Path, manifest: Path, owner_uid: int) -> None:
    if (source, manifest) != (DONOR, DONOR_MANIFEST):
        raise ImageMaintenanceError("donor inputs are not the exact protected vault pair")
    _trusted_parent(VAULT, VAULT, owner_uid)
    if not ImageMaintenance.immutable_file(source, owner_uid, mode=DONOR_MODE):
        raise ImageMaintenanceError("standalone donor lacks immutable root custody")


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
        info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    )


def _read_pinned_manifest(
    path: Path,
    source: Path,
    pins: dict[str, str],
    *,
    owner_uid: int,
    require_immutable: bool = False,
) -> None:
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != owner_uid
            or before.st_mode & 0o022
            or before.st_nlink != 1
            or before.st_size <= 0
            or before.st_size > 1024 * 1024
        ):
            raise ImageMaintenanceError("donor manifest custody differs")
        raw = os.read(fd, before.st_size + 1)
        after = os.fstat(fd)
        if _stamp(before) != _stamp(after) or _stamp(after) != _stamp(path.lstat()):
            raise ImageMaintenanceError("donor manifest changed while read")
    finally:
        os.close(fd)
    if require_immutable and not ImageMaintenance.immutable_file(path, owner_uid):
        raise ImageMaintenanceError("donor manifest lacks immutable root custody")
    try:
        manifest = json.loads(raw)
    except (ValueError, TypeError) as error:
        raise ImageMaintenanceError("donor manifest is invalid") from error
    if (
        not isinstance(manifest, dict)
        or manifest.get("candidate_path") != str(source)
        or any(manifest.get(key) != value for key, value in pins.items())
    ):
        raise ImageMaintenanceError("donor manifest does not match the approved eight pins")


def _copy_verified(
    source: Path, temporary: Path, expected_sha: str, owner_uid: int, *,
    group_gid: int | None = None,
) -> None:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    source_fd = os.open(source, flags)
    target_fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_TRUNC,
    )
    try:
        before = os.fstat(source_fd)
        target_before = os.fstat(target_fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != owner_uid
            or before.st_mode & 0o222
            or before.st_size == 0
            or before.st_nlink < 1
            or not stat.S_ISREG(target_before.st_mode)
            or target_before.st_uid != owner_uid
            or target_before.st_nlink != 1
            or target_before.st_size != 0
        ):
            raise ImageMaintenanceError("donor is empty or not a regular file")
        source_hash = hashlib.sha256()
        target_hash = hashlib.sha256()
        while chunk := os.read(source_fd, 4 * 1024 * 1024):
            source_hash.update(chunk)
            target_hash.update(chunk)
            view = memoryview(chunk)
            while view:
                written = os.write(target_fd, view)
                view = view[written:]
        os.fsync(target_fd)
        after = os.fstat(source_fd)
        named = source.lstat()
        if _stamp(before) != _stamp(after) or _stamp(after) != _stamp(named):
            raise ImageMaintenanceError("donor changed during protected staging")
        if source_hash.hexdigest() != expected_sha or target_hash.hexdigest() != expected_sha:
            raise ImageMaintenanceError("donor or staged bytes differ from the exact image pin")
        if group_gid is None:
            os.fchmod(target_fd, 0o444)
        else:
            os.fchown(target_fd, -1, group_gid)
            os.fchmod(target_fd, DONOR_MODE)
        os.fsync(target_fd)
    finally:
        os.close(source_fd)
        os.close(target_fd)


def verify_generation_writer_custody(maintenance: ImageMaintenance) -> None:
    """Require the installed locking archive adapter, not merely a policy key."""
    from .archive_overlays import ADAPTER, SERVICE, verify_installed_entrypoints

    _trusted_parent(ADAPTER.parent, ADAPTER.parent, maintenance.owner_uid)
    install = Path("/opt/runspindle-fleet/tools/runner_fleet")
    _trusted_parent(install, install, maintenance.owner_uid)
    policy = maintenance.held_policy()
    source = install / "archive_overlays.py"
    installed = sha256_file(source)
    if installed != policy["source_participants"]["archive_overlays"] or (
        installed != policy["external_participants"]["out-of-band-overlay-maintenance"]
    ):
        raise ImageMaintenanceError("installed archive and writer policy do not match")
    unit_execstart = subprocess.check_output(
        ["systemctl", "show", SERVICE, "--property=ExecStart", "--value"], text=True,
    ).strip()
    unit_text = subprocess.check_output(["systemctl", "cat", SERVICE], text=True)
    verify_installed_entrypoints(
        reviewed_source=source, unit_execstart=unit_execstart, unit_text=unit_text,
    )


def require_no_guest_processes(proc: Path = Path("/proc")) -> None:
    """Stop staging if guest custody is unresolved outside the ledger, too."""
    for child in proc.iterdir():
        if not child.name.isdecimal():
            continue
        try:
            name = (child / "comm").read_text().strip()
        except FileNotFoundError:
            continue
        if name.startswith(("qemu-system-", "qemu-kvm")) or name in ("kvm", "qemu"):
            raise ImageMaintenanceError("QEMU guests must be drained before ordinary qualification")


class ReadOnlyStagingLedger:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def all_resources(self) -> list[dict[str, Any]]:
        path = self.directory / "fleet.sqlite"
        if path.resolve(strict=True) != path or not path.is_file():
            raise ImageMaintenanceError("canonical staging ledger is unavailable")
        from contextlib import closing
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as database:
            try:
                database.row_factory = sqlite3.Row
                database.execute("BEGIN")
                _validate_schema(database)
                return [
                    dict(row) | {"details": json.loads(row["details"])}
                    for row in database.execute("SELECT * FROM resources ORDER BY created")
                ]
            finally:
                # Read transaction only. Explicitly close the SQLite handle.
                database.rollback()


def _new_generation_directory(maintenance: ImageMaintenance, directory: Path) -> None:
    parent = directory.parent
    try:
        parent.mkdir(mode=0o750)
    except FileExistsError:
        generation.directory_identity(maintenance, parent)
    else:
        if not maintenance.test_only:
            os.chown(parent, maintenance.owner_uid, maintenance.group_gid)
        parent.chmod(0o750)
        generation.directory_identity(maintenance, parent)
    try:
        directory.mkdir(mode=0o750)
    except FileExistsError as error:
        raise ImageMaintenanceError("ordinary generation already exists; preserve it for review") from error
    if not maintenance.test_only:
        os.chown(directory, maintenance.owner_uid, maintenance.group_gid)
    directory.chmod(0o750)
    generation.directory_identity(maintenance, directory)
    for path in (parent, parent.parent):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def stage_image(
    source: Path,
    donor_manifest: Path,
    *,
    state: Any,
    maintenance: ImageMaintenance,
    expected_pins: dict[str, str] | None = None,
    ordinary_generation: bool = False,
) -> tuple[Path, Path]:
    """Copy and publish a new immutable-by-policy digest path under one lock."""
    source, donor_manifest = Path(source), Path(donor_manifest)
    pins = dict(expected_pins or PINNED_DONOR_PINS)
    if not maintenance.test_only and pins != PINNED_DONOR_PINS:
        raise ImageMaintenanceError("production stager pins differ from the approved donor")
    if set(pins) != set(PINNED_DONOR_PINS) or (
        not maintenance.test_only and pins.get("sha256") != DONOR_SHA256
    ):
        raise ImageMaintenanceError("stager requires the exact eight-field donor pin set")
    destination = ROOT / "images" / f"sha256-{pins['sha256']}.qcow2"
    manifest_destination = ROOT / "images" / f"sha256-{pins['sha256']}.manifest.json"
    images_dir = destination.parent
    if maintenance.test_only:
        destination = maintenance.trusted_root / "images" / destination.name
        manifest_destination = maintenance.trusted_root / "images" / manifest_destination.name
        images_dir = destination.parent
    qualification = None
    if ordinary_generation:
        destination, manifest_destination, qualification = generation.paths(images_dir, pins["sha256"])
    with maintenance.locked(exclusive=True, participant="stage_image"):
        if not maintenance.test_only:
            verify_production_inputs(source, donor_manifest, maintenance.owner_uid)
        _read_pinned_manifest(
            donor_manifest,
            source,
            pins,
            owner_uid=maintenance.owner_uid,
            require_immutable=not maintenance.test_only,
        )
        rows = state.all_resources()
        baseline = None
        if ordinary_generation:
            if not maintenance.test_only:
                verify_generation_writer_custody(maintenance)
                require_no_guest_processes()
            baseline = generation.freeze_legacy(rows)
        else:
            maintenance.verify_references(
                rows, destination, pins["sha256"], forbid_target=False
            )
        if destination.exists() or destination.is_symlink() or manifest_destination.exists() or manifest_destination.is_symlink():
            raise ImageMaintenanceError("digest-addressed destination already exists")
        source_size = source.lstat().st_size
        if not maintenance.test_only:
            filesystem_free = shutil.disk_usage(images_dir).free
            thin_pool_free = pool_headroom_bytes()
            require_stage_headroom(
                images_dir, source_size,
                filesystem_free=filesystem_free,
                thin_pool_free=thin_pool_free,
            )
        if ordinary_generation:
            _new_generation_directory(maintenance, destination.parent)
            images_dir = destination.parent
        temp_fd, temp_name = tempfile.mkstemp(prefix=".stage-image-", dir=images_dir)
        os.close(temp_fd)
        temporary = Path(temp_name)
        manifest_temp: Path | None = None
        qualification_temp: Path | None = None
        try:
            mode = 0o444 if maintenance.test_only else DONOR_MODE
            if maintenance.test_only:
                _copy_verified(source, temporary, pins["sha256"], maintenance.owner_uid)
            else:
                _copy_verified(
                    source, temporary, pins["sha256"], maintenance.owner_uid,
                    group_gid=maintenance.group_gid,
                )
            maintenance.publish_new(
                temporary, destination, pins["sha256"], participant="stage_image"
            )
            maintenance.seal_file(destination, maintenance.owner_uid, mode)
            manifest = {"candidate_path": str(destination), **pins}
            payload = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
            fd, name = tempfile.mkstemp(prefix=".stage-manifest-", dir=images_dir)
            manifest_temp = Path(name)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                if not maintenance.test_only:
                    os.fchown(stream.fileno(), -1, maintenance.group_gid)
                os.fchmod(stream.fileno(), mode)
                os.fsync(stream.fileno())
            maintenance.publish_receipt_new(
                manifest_temp,
                manifest_destination,
                hashlib.sha256(payload).hexdigest(),
                participant="stage_image",
            )
            maintenance.seal_file(manifest_destination, maintenance.owner_uid, mode)
            if qualification is not None and baseline is not None:
                # This is the only admission marker. A partial pair stays
                # unavailable and remains evidence; never retry over its path.
                if not maintenance.test_only:
                    require_no_guest_processes()
                if generation.freeze_legacy(state.all_resources()) != baseline:
                    raise ImageMaintenanceError("legacy cohort changed during qualification")
                value = generation.certificate(
                    maintenance, destination, manifest_destination, pins["sha256"], baseline,
                )
                raw = generation.canonical(value)
                fd, name = tempfile.mkstemp(prefix=".stage-qualification-", dir=images_dir)
                qualification_temp = Path(name)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(raw)
                    stream.flush()
                    if not maintenance.test_only:
                        os.fchown(stream.fileno(), -1, maintenance.group_gid)
                    os.fchmod(stream.fileno(), mode)
                    os.fsync(stream.fileno())
                maintenance.publish_receipt_new(
                    qualification_temp, qualification, hashlib.sha256(raw).hexdigest(),
                    participant="stage_image",
                )
                maintenance.seal_file(qualification, maintenance.owner_uid, mode)
                generation.verify_admission(maintenance, rows, destination, pins["sha256"])
            return destination, manifest_destination
        finally:
            temporary.unlink(missing_ok=True)
            if manifest_temp is not None:
                manifest_temp.unlink(missing_ok=True)
            if qualification_temp is not None:
                qualification_temp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DONOR)
    parser.add_argument("--manifest", type=Path, default=DONOR_MANIFEST)
    parser.add_argument("--apply", action="store_true", help="publish the exact approved digest path")
    parser.add_argument("--ordinary-generation", action="store_true", help="qualify a fresh ordinary image namespace")
    args = parser.parse_args(argv)
    if not args.apply:
        print(json.dumps({"status": "blocked", "reason": "explicit --apply required"}))
        return 2
    if os.geteuid() != 0:
        raise SystemExit("protected image staging requires the existing root custodian")
    maintenance = ImageMaintenance.production()
    maintenance._policy()
    if args.ordinary_generation:
        state: Any = ReadOnlyStagingLedger(LEDGER)
    else:
        State.REQUIRE_IMAGE_MAINTENANCE = True
        state = State(LEDGER)
    try:
        image, manifest = stage_image(
            args.source, args.manifest, state=state, maintenance=maintenance,
            ordinary_generation=args.ordinary_generation,
        )
        print(json.dumps({"status": "staged", "image": str(image), "manifest": str(manifest)}))
        return 0
    finally:
        if not args.ordinary_generation:
            state.db.close()


if __name__ == "__main__":
    raise SystemExit(main())
