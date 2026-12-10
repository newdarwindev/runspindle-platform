"""Locking adapter for the installed Strix overlay archival operation.

The original utility has no established repository provenance. This reviewed
entrypoint verifies its exact archived bytes, serializes its execution with all
image publishers and guest references, and reconciles durable archive receipts
before releasing any retained base-image reference.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import runpy
import sys
import subprocess
from pathlib import Path
from typing import Any, Callable

if __package__:
    from .image_maintenance import ImageMaintenance, ImageMaintenanceError, sha256_file
    from .state import State
else:  # Installed at /usr/local/libexec and launched with Python isolated mode.
    sys.path.insert(0, "/opt/runspindle-fleet")
    from tools.runner_fleet.image_maintenance import ImageMaintenance, ImageMaintenanceError, sha256_file
    from tools.runner_fleet.state import State

ROOT = Path("/var/lib/runspindle-fleet")
LEDGER = Path("/home/standard/.local/state/runspindle-fleet")
RECEIPTS = Path("/srv/builds/strix-overlay-retention")
ADAPTER = Path("/usr/local/libexec/runspindle-strix-archive-overlays.py")
LEGACY = Path(
    "/usr/local/libexec/runspindle-strix-archive-overlays.legacy-1da0eda10e97.py"
)
SERVICE = "runspindle-strix-overlay-retention.service"
LEGACY_SHA256 = "1da0eda10e97de31663a26ee9c432e0833cf507e8c96aaa66973d8131441fb41"
DONOR = ROOT / "images/candidate-45811b5b28f5.qcow2"
DONOR_SHA256 = "a5db32338fd6721c53e5b5078d82220c4186181a25da28b6aee726787f632cd0"
STAGED_ROOT = ROOT / "images" / f"sha256-{DONOR_SHA256}.qcow2"
ALTERNATE = ROOT / "images/demo-prepared-e7782d0f0083.qcow2"
ALTERNATE_SHA256 = "e7782d0f00834394fd7ce16b003657c7b5193a66049bb2a6b2d9fc104fe28b1a"
RECEIPT_FIELDS = {
    "original", "archive", "restored_sha256", "backing", "uid", "gid", "mode", "restore"
}


def _stamp(info: os.stat_result) -> list[int]:
    return [
        info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
        info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    ]


def _archive_resource_id(original: Path, root: Path) -> str:
    expected_parent = original.parent.parent
    try:
        expected_parent.relative_to(root / "retained")
    except ValueError as error:
        raise ImageMaintenanceError("archive receipt source is outside retained custody") from error
    identity = expected_parent.name
    if not re.fullmatch(r"[0-9a-f]{32}", identity) or original.name != "disk.qcow2":
        raise ImageMaintenanceError("archive receipt source identity is invalid")
    if original.parent.name != "slot-originals":
        raise ImageMaintenanceError("archive receipt source directory is invalid")
    return identity


def verify_unit_execstart(value: str, adapter_path: Path = ADAPTER) -> None:
    expected = (
        "/usr/bin/python3 -I -B " + str(adapter_path) + " --apply"
    )
    if not isinstance(value, str) or f"argv[]={expected} ;" not in value:
        raise ImageMaintenanceError("archive service does not invoke the reviewed locking adapter")


def verify_unit_text(text: str, adapter_path: Path = ADAPTER) -> None:
    rows = [line.strip() for line in text.splitlines() if line.startswith("ExecStart=")]
    if rows != ["ExecStart=/usr/bin/python3 -I -B " + str(adapter_path) + " --apply"]:
        raise ImageMaintenanceError("archive unit ExecStart differs from the reviewed adapter")
    if "TimeoutStartSec=8min" not in text or "MemoryMax=512M" not in text:
        raise ImageMaintenanceError("archive unit time or memory bound differs")
    mounts = next((line for line in text.splitlines() if line.startswith("RequiresMountsFor=")), "")
    for path in ("/srv/builds", "/srv/runspindle-capacity-20261115", str(ROOT), str(LEDGER)):
        if path not in mounts:
            raise ImageMaintenanceError("archive unit is missing a required mount dependency")


def verify_installed_entrypoints(
    *,
    adapter_path: Path = ADAPTER,
    reviewed_source: Path,
    legacy_path: Path = LEGACY,
    unit_execstart: str,
    unit_text: str,
    owner_uid: int = 0,
) -> None:
    verify_unit_execstart(unit_execstart, adapter_path)
    verify_unit_text(unit_text, adapter_path)
    for path, expected_hash, expected_mode in (
        (adapter_path, sha256_file(reviewed_source), 0o755),
        (legacy_path, LEGACY_SHA256, 0o440),
    ):
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != owner_uid
            or stat.S_IMODE(info.st_mode) != expected_mode
            or info.st_nlink != 1
            or sha256_file(path) != expected_hash
        ):
            raise ImageMaintenanceError("installed archive executable identity differs")


def _run_zstd_digest(path: Path, runner: Callable[..., Any] = subprocess.Popen) -> str:
    process = runner(
        ["zstd", "-q", "-dc", "--", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if process.stdout is None:
        raise ImageMaintenanceError("archive decompressor stdout is unavailable")
    try:
        digest = hashlib.file_digest(process.stdout, "sha256").hexdigest()
    finally:
        process.stdout.close()
    if process.wait() != 0:
        raise ImageMaintenanceError("archived overlay decompression failed")
    return digest


class ArchiveAdapter:
    def __init__(
        self,
        state: State,
        maintenance: ImageMaintenance,
        *,
        root: Path = ROOT,
        receipt_root: Path = RECEIPTS,
        legacy: Path = LEGACY,
        decompress: Callable[[Path], str] = _run_zstd_digest,
        allowed_backings: tuple[tuple[Path, str], ...] | None = None,
        legacy_executor: Callable[["ArchiveAdapter"], None] | None = None,
        legacy_sha256: str = LEGACY_SHA256,
    ) -> None:
        self.state = state
        self.maintenance = maintenance
        self.root = Path(root)
        self.receipt_root = Path(receipt_root)
        self.legacy = Path(legacy)
        self.decompress = decompress
        self.allowed_backings = allowed_backings if allowed_backings is not None else (
            (DONOR, DONOR_SHA256), (STAGED_ROOT, DONOR_SHA256), (ALTERNATE, ALTERNATE_SHA256)
        )
        self.legacy_executor = legacy_executor
        self.legacy_sha256 = legacy_sha256

    def _load_receipt(self, path: Path) -> dict[str, Any]:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ImageMaintenanceError("archive receipt is not a unique regular file")
        value = json.loads(path.read_text())
        if not isinstance(value, dict) or set(value) != RECEIPT_FIELDS:
            raise ImageMaintenanceError("archive receipt schema differs")
        if (
            not isinstance(value.get("restored_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", value["restored_sha256"])
            or not isinstance(value.get("backing"), dict)
            or not isinstance(value.get("original"), str)
            or not isinstance(value.get("archive"), str)
        ):
            raise ImageMaintenanceError("archive receipt identity is malformed")
        return value

    def _seal_archive_receipt(self, path: Path, expected_sha256: str) -> list[int]:
        if sha256_file(path) != expected_sha256:
            raise ImageMaintenanceError("archive custody bytes changed")
        if not ImageMaintenance.immutable_file(path, self.maintenance.owner_uid):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ImageMaintenanceError("archive custody file is not unique")
            if os.geteuid() == 0 and info.st_uid != self.maintenance.owner_uid:
                os.chown(path, self.maintenance.owner_uid, -1)
            os.chmod(path, 0o400)
            self.maintenance.seal_file(path, self.maintenance.owner_uid, 0o400)
        if not ImageMaintenance.immutable_file(path, self.maintenance.owner_uid):
            raise ImageMaintenanceError("archive custody seal is unverified")
        if sha256_file(path) != expected_sha256:
            raise ImageMaintenanceError("archive custody changed during sealing")
        return _stamp(path.lstat())

    def reconcile_receipts(self) -> None:
        """Seal complete archive pairs, then persist them before source cleanup."""
        if not self.receipt_root.is_dir() or self.receipt_root.is_symlink():
            raise ImageMaintenanceError("archive receipt directory is unavailable")
        for receipt_path in sorted(self.receipt_root.glob("*.json")):
            if receipt_path.is_symlink():
                raise ImageMaintenanceError("linked archive receipt found")
            receipt = self._load_receipt(receipt_path)
            original = Path(receipt["original"])
            archive = Path(receipt["archive"])
            identity = _archive_resource_id(original, self.root)
            if receipt_path.stem != identity:
                raise ImageMaintenanceError("archive receipt filename differs from resource")
            if archive.parent != self.receipt_root:
                raise ImageMaintenanceError("archive destination is outside allowed retention roots")
            archive_sha = sha256_file(archive)
            if self.decompress(archive) != receipt["restored_sha256"]:
                raise ImageMaintenanceError("archive bytes do not restore to the original digest")
            backing = receipt["backing"]
            base_path = Path(backing.get("base_path", ""))
            base_sha = backing.get("base_sha256")
            if (base_path, base_sha) not in self.allowed_backings:
                raise ImageMaintenanceError("archive receipt backing is not an independently pinned image")
            if sha256_file(base_path) != base_sha:
                raise ImageMaintenanceError("archive backing bytes differ from the qualified pin")
            resource = next(
                (row for row in self.state.all_resources() if row.get("id") == identity), None
            )
            if (
                resource is None
                or resource.get("phase") != "destroyed"
                or resource.get("details", {}).get("original_retention_complete") is not True
                or resource.get("details", {}).get("pilot_result", {}).get("cleanup") != "verified"
            ):
                raise ImageMaintenanceError("archive source is not a verified destroyed resource")
            details = resource["details"]
            dependencies = details.get("image_retained_dependencies_v1")
            if not isinstance(dependencies, list):
                raise ImageMaintenanceError("archive source has no durable retained-image reference")
            matching = [row for row in dependencies if isinstance(row, dict) and row.get("overlay_path") == str(original)]
            if len(matching) != 1:
                raise ImageMaintenanceError("archive source reference is missing or ambiguous")
            dependency = matching[0]
            if dependency.get("overlay_sha256") != receipt["restored_sha256"]:
                raise ImageMaintenanceError("archive receipt differs from retained overlay reference")
            if (dependency.get("backing_path"), dependency.get("backing_sha256")) != (str(base_path), base_sha):
                raise ImageMaintenanceError("archive receipt differs from retained backing reference")
            backing_identity = dependency.get("backing_identity")
            base_info = base_path.lstat()
            if _stamp(base_info) != backing_identity:
                raise ImageMaintenanceError("archive backing identity differs from durable reference")
            ancestors = []
            ancestor = backing.get("base_ancestor")
            if ancestor is not None:
                ancestor_path = Path(ancestor.get("base_path", ""))
                ancestor_sha = ancestor.get("base_sha256")
                if (ancestor_path, ancestor_sha) != (DONOR, DONOR_SHA256):
                    raise ImageMaintenanceError("archive backing ancestry differs from qualified root")
                ancestors.append({
                    "path": str(ancestor_path), "sha256": ancestor_sha,
                    "identity": _stamp(ancestor_path.lstat()),
                })
            try:
                original_info = original.lstat()
            except FileNotFoundError:
                original_info = None
            if original_info is not None and (
                _stamp(original_info) != dependency.get("overlay_identity")
                or sha256_file(original) != dependency["overlay_sha256"]
            ):
                raise ImageMaintenanceError("archive source changed before reference update")
            archive_identity = self._seal_archive_receipt(archive, archive_sha)
            receipt_sha = sha256_file(receipt_path)
            receipt_identity = self._seal_archive_receipt(receipt_path, receipt_sha)
            archived_dependency = {
                **dependency,
                "archive_path": str(archive),
                "archive_sha256": sha256_file(archive),
                "archive_identity": archive_identity,
                "receipt_path": str(receipt_path),
                "receipt_sha256": sha256_file(receipt_path),
                "receipt_identity": receipt_identity,
                "backing_ancestors": ancestors,
            }
            replacement = [
                archived_dependency if row is dependency else row
                for row in dependencies
            ]
            self.state.update(
                resource,
                "destroyed",
                retention_custody_verified=True,
                image_retained_dependencies_v1=replacement,
            )
            if original_info is None:
                continue
            if _stamp(original.lstat()) != dependency.get("overlay_identity"):
                raise ImageMaintenanceError("archive source changed before recovery cleanup")
            if self.decompress(archive) != dependency["overlay_sha256"]:
                raise ImageMaintenanceError("recovery archive no longer matches source reference")
            original.unlink()
            directory_fd = os.open(original.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)

    def _execute_legacy(self) -> None:
        if self.legacy_executor is not None:
            self.legacy_executor(self)
            return
        loaded = runpy.run_path(str(self.legacy))
        main = loaded["main"]
        # run_path returns a copy; the legacy functions resolve names in
        # their defining namespace, not the mapping returned by run_path.
        namespace = main.__globals__
        original_archive = namespace["archive_overlay"]
        original_backings = namespace.get("backing_images")
        if original_archive is not loaded["archive_overlay"] or original_archive.__globals__ is not namespace:
            raise ImageMaintenanceError("legacy writer does not share the verified entrypoint namespace")
        namespace.update(
            FLEET=self.root,
            LEDGER=self.state.directory / "fleet.sqlite",
            RECEIPTS=self.receipt_root,
        )

        def protected_backings(binding):
            if (
                isinstance(binding, dict)
                and (binding.get("base_path"), binding.get("base_sha256")) == (str(STAGED_ROOT), DONOR_SHA256)
                and (STAGED_ROOT, DONOR_SHA256) in self.allowed_backings
                and "base_ancestor" not in binding
            ):
                return (binding,)
            return original_backings(binding)

        if original_backings is not None:
            namespace["backing_images"] = protected_backings

        # The installed writer unlinks the source immediately after writing its
        # receipt. Defer only that retained overlay unlink until the adapter has
        # validated the archive pair and committed the durable dependency.
        deferred: list[Path] = []
        base_path_type = type(Path())

        class DeferredPath(base_path_type):
            def unlink(path_self, missing_ok: bool = False) -> None:
                if (
                    path_self.parent.name == "slot-originals"
                    and path_self.name == "disk.qcow2"
                    and path_self.parent.parent.parent == self.root / "retained"
                ):
                    deferred.append(Path(path_self))
                    return
                super().unlink(missing_ok=missing_ok)

        namespace["Path"] = DeferredPath

        def protected_archive(path, info, binding, output_budget, _requested_path):
            identity = path.parents[1].name
            target = self.receipt_root / f"{identity}.qcow2.zst"
            if os.path.lexists(target):
                raise FileExistsError("Digest/identity archive already exists; no overwrite")
            free = os.statvfs(self.receipt_root)
            available = free.f_bavail * free.f_frsize
            if available < output_budget + 5 * 1024**3:
                raise RuntimeError("Build-volume archive headroom is below the retained reserve")
            return original_archive(path, info, binding, output_budget, target)

        namespace["archive_overlay"] = protected_archive
        old_argv = sys.argv
        try:
            sys.argv = [str(self.legacy), "--apply"]
            main()
        finally:
            sys.argv = old_argv
        # The caller immediately reconciles receipts under this same exclusive
        # lock; that path persists the reference before performing the unlink.
        self._deferred_legacy_unlinks = tuple(deferred)

    def verify_all_references(self) -> None:
        rows = self.state.all_resources()
        for resource in rows:
            reference = resource.get("details", {}).get("image_reference_v1")
            if not isinstance(reference, dict):
                if resource.get("phase") == "destroyed" and resource.get("details", {}).get("image_reference_audit") is True:
                    continue
                if resource.get("details", {}).get("host") == "macbook":
                    continue
                raise ImageMaintenanceError("archive refused while any fleet image reference is unknown")
            self.maintenance.verify_references(
                rows, Path(reference["path"]), reference["sha256"], forbid_target=False
            )

    def run(self, *, apply: bool, unit_execstart: str | None = None, unit_text: str | None = None) -> None:
        if not apply:
            raise ImageMaintenanceError("explicit --apply is required")
        if os.geteuid() != self.maintenance.owner_uid:
            raise ImageMaintenanceError("archive operation requires the existing root custodian")
        if unit_execstart is None:
            unit_execstart = subprocess.check_output(
                ["systemctl", "show", SERVICE, "--property=ExecStart", "--value"], text=True
            ).strip()
        if unit_text is None:
            unit_text = subprocess.check_output(["systemctl", "cat", SERVICE], text=True)
        verify_unit_execstart(unit_execstart)
        verify_unit_text(unit_text)
        with self.state.lock(exclusive_image_maintenance=True):
            self.verify_all_references()
            self.reconcile_receipts()
            self.verify_all_references()
            info = self.legacy.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.maintenance.owner_uid
                or stat.S_IMODE(info.st_mode) != 0o440
                or info.st_nlink != 1
                or sha256_file(self.legacy) != self.legacy_sha256
            ):
                raise ImageMaintenanceError("legacy archive implementation identity is unverified")
            self._execute_legacy()
            self.reconcile_receipts()
            self.verify_all_references()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if not args.apply:
        raise SystemExit("Explicit --apply is required")
    if os.geteuid() != 0:
        raise SystemExit("Archive service requires the existing root custodian")
    unit_execstart = subprocess.check_output(
        ["systemctl", "show", SERVICE, "--property=ExecStart", "--value"], text=True
    ).strip()
    unit_text = subprocess.check_output(["systemctl", "cat", SERVICE], text=True)
    verify_installed_entrypoints(
        reviewed_source=Path("/opt/runspindle-fleet/tools/runner_fleet/archive_overlays.py"),
        unit_execstart=unit_execstart,
        unit_text=unit_text,
    )
    maintenance = ImageMaintenance.production()
    maintenance._policy()
    State.REQUIRE_IMAGE_MAINTENANCE = True
    state = State(LEDGER)
    try:
        adapter = ArchiveAdapter(state, maintenance)
        adapter.run(apply=True, unit_execstart=unit_execstart, unit_text=unit_text)
    finally:
        state.db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
