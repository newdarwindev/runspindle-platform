#!/usr/bin/env python3
"""Build and seal a pinned image in a reserved, isolated preparation guest."""

import argparse
import grp
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from typing import Any

from tools.runner_fleet import backend as _backend
from tools.runner_fleet import model as _model
from tools.runner_fleet import state as _state
from tools.runner_fleet.cached_staging import prepare_inputs
from tools.runner_fleet.identity import binding
from tools.runner_fleet.input_cache import InputCache
from tools.runner_fleet.retention import capture_bytes, capture_file
from tools.runner_fleet.image_maintenance import (
    ImageMaintenance,
    require_production_policy,
)

# Existing process/state helpers exchange dynamic JSON records. Their boundary
# remains explicit; new staged closure and identity validation stay fully typed.
Backend: Any = _backend.Backend
ROOT = _backend.ROOT
digest: Any = _backend.digest
execute: Any = _backend.execute
helper: Any = _backend.helper
GIB = 1024**3
# Four ordinary slots: four 24 GiB overlays + 1 GiB overhead each,
# plus another 24 GiB of shared physical headroom (same as Strix admission).
ORDINARY_POOL_RESERVE_GIB = 124
POOL = "pve-data-tpool"
SOURCE = _model.ROOT
State: Any = _state.State
config: Any = _model.config


def require_build_group() -> int:
    try:
        group = grp.getgrnam("runspindle-fleet").gr_gid
    except KeyError as error:
        raise SystemExit(
            "Existing fleet group required; no membership changes"
        ) from error
    if group not in {os.getgid(), *os.getgroups()}:
        raise SystemExit(
            "Existing fleet group must be active before build; no fallback"
        )
    return group


def verify_private_candidate(candidate: Path, group: int) -> None:
    info = candidate.stat()
    if (
        candidate.is_symlink()
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_gid != group
        or stat.S_IMODE(info.st_mode) != 0o440
        or "system.posix_acl_access" in os.listxattr(candidate)
        or not os.access(candidate, os.R_OK)
    ):
        raise RuntimeError("Candidate must be private root:fleet0440 and readable")


def verify_private_staging(directory: Path, group: int) -> None:
    info = directory.stat()
    if (
        directory.is_symlink()
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_gid != group
        or stat.S_IMODE(info.st_mode) != 0o750
        or {"system.posix_acl_access", "system.posix_acl_default"}
        & set(os.listxattr(directory))
    ):
        raise RuntimeError("Private root:fleet0750 staging without ACLs required")


def verify_image_parent(directory: Path) -> None:
    info = directory.stat()
    if (
        directory.is_symlink()
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or {"system.posix_acl_access", "system.posix_acl_default"}
        & set(os.listxattr(directory))
    ):
        raise RuntimeError("Root-owned image parent without writable aliases required")


def _publish_private_candidate(temporary: Path, candidate: Path, group: int) -> None:
    verify_private_candidate(temporary, group)
    original = temporary.stat()
    if original.st_dev != candidate.parent.stat().st_dev:
        raise RuntimeError("Candidate publication must stay on one filesystem")
    try:
        execute(
            [
                "sudo",
                "-n",
                "mv",
                "--no-copy",
                "--no-clobber",
                "--no-target-directory",
                str(temporary),
                str(candidate),
            ]
        )
    except subprocess.CalledProcessError as error:
        raise RuntimeError(
            "Private candidate install uncertain; artifacts retained"
        ) from error
    verify_private_candidate(candidate, group)
    installed = candidate.stat()
    if temporary.exists() or (installed.st_dev, installed.st_ino) != (
        original.st_dev,
        original.st_ino,
    ):
        raise RuntimeError("Private candidate install uncertain; artifacts retained")


def publish_private_candidate(temporary: Path, candidate: Path, group: int) -> None:
    if candidate.parent == ROOT / "images":
        with ImageMaintenance.production().locked(
            exclusive=True, participant="build_image"
        ):
            _publish_private_candidate(temporary, candidate, group)
        return
    _publish_private_candidate(temporary, candidate, group)


def prune_candidate(state: Any, candidate: Path, expected_sha256: str) -> None:
    """Remove one private candidate only under exclusive lock and no references."""
    candidate = Path(candidate)
    if (
        candidate.parent != ROOT / "images"
        or not re.fullmatch(r"candidate-[0-9a-f]{12}\.qcow2", candidate.name)
        or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
    ):
        raise RuntimeError("Unsupported candidate prune target")
    maintenance = ImageMaintenance.production()
    maintenance.prune_image(state, candidate, expected_sha256)


def require_build_capacity(root: Path, reserve_gib: int) -> dict[str, int]:
    # Slot overlay + sealed candidate + independent retained guest snapshot.
    # Eight GiB also cover incremental receipts and preparation growth.
    required = reserve_gib + 3 * _backend.GUEST_DISK_GIB + 8
    available = shutil.disk_usage(root).free
    if available < required * 1024**3:
        raise SystemExit(
            f"Image build needs {required} GiB including reserve and retention"
        )
    return {"available_bytes": available, "required_gib": required}


def preparation_pool_free_bytes(root: Path) -> int:
    """Read exact shared allocation counters for the actual fleet volume."""
    try:
        device = root.stat().st_dev
        slaves = Path(f"/sys/dev/block/{os.major(device)}:{os.minor(device)}/slaves")
        (pool_name,) = tuple(
            (slave / "dm/name").read_text().strip() for slave in slaves.iterdir()
        )
        if pool_name != POOL:
            raise ValueError("fleet volume is not on the expected thin pool")
        table, status = (
            execute(
                ["sudo", "-n", "dmsetup", verb, *flags, POOL], timeout=20
            ).stdout.split()
            for verb, flags in (("table", []), ("status", ["--noflush"]))
        )
        used, total = map(int, status[5].split("/"))
        meta_used, meta_total = map(int, status[4].split("/"))
        chunk = int(table[5])
        if (
            table[:3] != status[:3]
            or table[0] != "0"
            or table[2] != "thin-pool"
            or status[7] != "rw"
            or not 0 <= used <= total
            or total <= 0
            or chunk <= 0
            or chunk * total != int(table[1])
            or not 0 <= meta_used * 5 < meta_total * 4
        ):
            raise ValueError("invalid thin-pool identity or counters")
        return (total - used) * chunk * 512
    except (
        OSError,
        ValueError,
        IndexError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        raise RuntimeError(
            "Preparation retention backing capacity unknown; guest retained"
        ) from error


def finish_preparation_guest(
    state: Any,
    backend: Any,
    resource: dict[str, Any],
    candidate: Path,
    group: int,
    manifest: dict[str, Any],
    manifest_receipt: Path,
    log: Path,
    reserve_gib: int,
) -> dict[str, Any]:
    """Leave all evidence on failure; omit only a verified redundant stopped overlay."""
    resource = current_reservation(state, resource)
    if len(state.active()) != 1:
        raise RuntimeError("Another fleet reservation exists; guest retained")
    if (
        resource.get("repository") != "runspindle-platform"
        or resource.get("requested_job") != -2
    ):
        raise RuntimeError("Only Platform image-preparation retention is optional")
    directory = backend.directory(resource)
    expected = manifest["sha256"]
    disposition: dict[str, Any] = {
        "resource_id": resource["id"],
        "candidate_sha256": expected,
        "status": "blocked_unknown_backing",
    }
    try:
        pool_free = preparation_pool_free_bytes(ROOT)
    except RuntimeError:
        capture_bytes(
            directory,
            "preparation-retention-decision.json",
            json.dumps(disposition).encode(),
        )
        raise
    # Do not count future reclaim from moving or discarding the original. The
    # independent full snapshot may consume one overlay plus the existing build margin.
    required = (
        max(ORDINARY_POOL_RESERVE_GIB, reserve_gib) + _backend.GUEST_DISK_GIB + 8
    ) * GIB
    filesystem_free = min(shutil.disk_usage(path).free for path in (ROOT, directory))
    omit = min(pool_free, filesystem_free) < required
    disposition.update(
        pool_free_bytes=pool_free,
        filesystem_free_bytes=filesystem_free,
        snapshot_required_bytes=required,
        status="omit_optional_overlay" if omit else "retain_overlay",
    )
    if not omit:
        capture_bytes(
            directory,
            "preparation-retention-decision.json",
            json.dumps(disposition).encode(),
        )
        backend.destroy(resource)
        return disposition

    disk = backend.slot(resource) / "disk.qcow2"
    before = disk.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise RuntimeError(
            "Preparation guest overlay identity is uncertain; guest retained"
        )
    verify_private_candidate(candidate, group)
    candidate_stamp = _backend._image_stamp(candidate.lstat())
    candidate_info = candidate.lstat()
    if candidate_info.st_size <= 0 or candidate_info.st_nlink != 1:
        raise RuntimeError(
            "Preparation candidate identity is uncertain; guest retained"
        )
    info = json.loads(
        execute(
            ["qemu-img", "info", "--output=json", "-f", "qcow2", str(candidate)],
            timeout=20,
        ).stdout
    )
    format_data = info.get("format-specific", {}).get("data", {})
    if (
        info.get("format") != "qcow2"
        or "backing-filename" in info
        or "full-backing-filename" in info
        or "data-file" in format_data
    ):
        raise RuntimeError("Preparation candidate is not standalone; guest retained")
    compare = execute(
        [
            "qemu-img",
            "compare",
            "-f",
            "qcow2",
            "-F",
            "qcow2",
            str(disk),
            str(candidate),
        ],
        timeout=600,
        check=False,
    )
    capture_bytes(
        directory,
        "preparation-candidate-compare.json",
        json.dumps(
            {"returncode": compare.returncode, "candidate_sha256": expected}
        ).encode(),
    )
    if compare.returncode != 0:
        raise RuntimeError("Candidate differs from preparation guest; guest retained")

    def verify_replacement() -> None:
        verify_private_candidate(candidate, group)
        if (
            _backend._image_stamp(candidate.lstat()) != candidate_stamp
            or digest(candidate) != expected
            or json.loads(manifest_receipt.read_text()) != manifest
            or digest(log) != manifest["build_log_sha256"]
        ):
            raise RuntimeError(
                "Candidate or preparation evidence changed; guest retained"
            )

    capture_bytes(
        directory,
        "preparation-retention-decision.json",
        json.dumps(disposition).encode(),
    )
    backend.destroy(
        resource,
        prepared_disk_replacement=verify_replacement,
        prepared_disk_stamp=_backend._image_stamp(before),
    )
    return disposition


def require_build_runtime(
    memory_gib: int,
    reserve_gib: int,
    capacity: int,
    meminfo: Path = Path("/proc/meminfo"),
) -> dict[str, int]:
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise SystemExit("Existing principal lacks KVM access; no privilege fallback")
    available = next(
        (
            int(line.split()[1]) * 1024
            for line in meminfo.read_text().splitlines()
            if line.startswith("MemAvailable:")
        ),
        0,
    )
    required = (reserve_gib + memory_gib * capacity) * 1024**3
    if available < required:
        raise SystemExit("Insufficient memory including configured host reserve")
    return {"available_bytes": available, "required_bytes": required}


def current_reservation(state: Any, resource: dict[str, Any]) -> dict[str, Any]:
    matching = [
        row
        for row in state.active()
        if row["id"] == resource["id"] and row["slot"] == resource["slot"]
    ]
    if len(matching) != 1:
        raise RuntimeError("Build reservation is missing or ambiguous; no cleanup")
    current: dict[str, Any] = matching[0]
    return current


def require_sole_preparation(
    state: Any, resource: dict[str, Any], source: str
) -> dict[str, Any]:
    rows = state.active()
    if len(rows) != 1:
        raise RuntimeError("Preparation no longer owns the drained fleet")
    current: dict[str, Any] = rows[0]
    if (
        current["id"] != resource["id"]
        or current["slot"] != resource["slot"]
        or current["repository"] != "runspindle-platform"
        or current["requested_job"] != -2
        or current["details"]["requested_source"]["head_sha"] != source
    ):
        raise RuntimeError("Preparation reservation or requested source changed")
    return current


@contextmanager
def preparation_phase(
    state: Any, resource: dict[str, Any], source: str, *, publishing: bool = False
) -> Iterator[dict[str, Any]]:
    """Take the shared or exclusive custody lock before the state lock."""
    with state.lock(exclusive_image_maintenance=publishing):
        yield require_sole_preparation(state, resource, source)


def require_build_storage(root: Path, state_directory: Path) -> dict[str, int]:
    if not root.is_mount() or not state_directory.is_mount():
        raise SystemExit("Approved dedicated fleet and state mounts are required")
    device = root.stat().st_dev
    if state_directory.stat().st_dev != device or device == Path("/").stat().st_dev:
        raise SystemExit(
            "Fleet/state must share dedicated storage; no stale root fallback"
        )
    return {"device": device}


def verify_build_source(source_sha: str, source_binding: dict[str, str]) -> None:
    observed_sha = subprocess.check_output(
        ["git", "-C", str(SOURCE), "rev-parse", "HEAD"], text=True
    ).strip()
    dirty = subprocess.check_output(
        ["git", "-C", str(SOURCE), "status", "--porcelain", "--untracked-files=all"],
        text=True,
    ).strip()
    if observed_sha != source_sha or dirty or binding(SOURCE) != source_binding:
        raise RuntimeError(
            "Build source drift; guest/artifacts retained without qualification"
        )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input-cache-root",
        type=Path,
        default=Path.home() / ".cache/runspindle/inputs/sha256",
        help="Shared digest cache; requires 30 GiB free reserve, never evicts",
    )
    args = parser.parse_args([] if argv is None else argv)
    require_production_policy()
    State.REQUIRE_IMAGE_MAINTENANCE = True
    cfg = config()
    require_build_capacity(ROOT, cfg["hosts"]["strix"]["minimum_disk_gib"])
    require_build_runtime(
        cfg["lanes"]["strix-linux-x64"]["memory_gib"],
        cfg["hosts"]["strix"]["reserve_memory_gib"],
        1,  # Image preparation reserves and boots exactly one guest.
    )
    state_directory = Path.home() / ".local/state/runspindle-fleet"
    require_build_storage(ROOT, state_directory)
    fleet_group = require_build_group()
    verify_image_parent(ROOT)
    verify_image_parent(ROOT / "images")
    state = State(state_directory)
    pins = json.loads((SOURCE / "fleet/image-inputs.json").read_text())
    source_sha = subprocess.check_output(
        ["git", "-C", str(SOURCE), "rev-parse", "HEAD"], text=True
    ).strip()
    if subprocess.check_output(
        ["git", "-C", str(SOURCE), "status", "--porcelain", "--untracked-files=all"],
        text=True,
    ).strip():
        raise SystemExit("Image preparation requires a clean exact source checkout")
    source_binding = binding(SOURCE)
    download = state.directory / "downloads/ubuntu.img"
    download.parent.mkdir(mode=0o700, exist_ok=True)
    with state.lock():
        if state.active():
            raise SystemExit("Existing reservations must be reconciled first")
        cache = InputCache(args.input_cache_root)

        def acquire_ubuntu() -> None:
            execute(
                [
                    "curl",
                    "-fL",
                    "--retry",
                    "2",
                    pins["ubuntu"]["url"],
                    "-o",
                    str(download),
                ],
                timeout=600,
            )

        prepare_inputs(SOURCE, download.parent, cache, acquire_ubuntu)
        base = ROOT / "images/ubuntu-base.qcow2"
        if (
            base.is_symlink()
            or not base.is_file()
            or base.stat().st_uid != 0
            or base.stat().st_mode & 0o222
            or digest(base) != pins["ubuntu"]["sha256"]
        ):
            raise SystemExit(
                "Existing sealed pinned Ubuntu base required; no file replaced"
            )
        resource = state.reserve(
            {"repository": "runspindle-platform", "id": -2, "head_sha": source_sha},
            details={
                "image_path": str(base),
                "image_sha256": pins["ubuntu"]["sha256"],
            },
        )
        backend = Backend(state, base, preparation_source_sha=source_sha)
        try:
            backend.create(resource, prepare=True)
            deadline = time.monotonic() + 240
            while not backend.ready(resource):
                if time.monotonic() > deadline:
                    raise RuntimeError("Preparation boot timeout")
                time.sleep(2)
            backend.isolation(resource, check_tooling=False)
            staged = [
                "requirements-quality.txt",
                "quality-node/package.json",
                "quality-node/package-lock.json",
                "quality-node-modules.tar.gz",
                "actions-runner-linux-x64-2.338.2.tar.gz",
                "rust-1.94.1-x86_64-unknown-linux-gnu.tar.xz",
                "node.tar.xz",
                pins["temporal"]["filename"],
                "LICENSE-CLI",
                "core-source.tar.gz",
                "host-source.tar.gz",
                "cargo-closure.tar.gz",
                "builder-closure.tar.gz",
            ]
            staged.extend(
                "quality-wheels/" + row["filename"]
                for row in json.loads(
                    (SOURCE / pins["quality"]["closure"]).read_text()
                )["wheels"]
            )
            for relative in staged:
                backend.copy_prepared(resource, download.parent / relative, relative)
            closure = pins["offline_rust_dependencies"]
            exports = "".join(
                f"export {name}={shlex.quote(closure[key])}\n"
                for name, key in (
                    ("RUNSPINDLE_CORE_SHA", "core"),
                    ("RUNSPINDLE_HOST_SHA", "host"),
                )
            )
            verify_build_source(source_sha, source_binding)
            preparation_script = _backend.frozen_preparation_text(
                SOURCE, source_sha, "tools/runner_fleet/prepare_image.sh"
            )
            result = backend.ssh(
                resource,
                exports + preparation_script,
                timeout=3600,
                check=False,
                retain_nonsecret_output=True,
            )
            log = capture_bytes(
                backend.directory(resource),
                "image-build.log",
                (result.stdout + result.stderr).encode(),
            )
            manifests = [
                line.removeprefix("RUNSPINDLE_IMAGE=")
                for line in result.stdout.splitlines()
                if line.startswith("RUNSPINDLE_IMAGE=")
            ]
            if len(manifests) != 1 or result.returncode not in (0, 255):
                raise RuntimeError(
                    "Image build did not emit one terminal package/license manifest"
                )
            manifest = json.loads(manifests[0])
            verify_build_source(source_sha, source_binding)
            deadline = time.monotonic() + 60
            while helper("observe", resource["slot"]).get("ActiveState") in (
                "active",
                "activating",
            ):
                if time.monotonic() > deadline:
                    raise RuntimeError("Image preparation did not shut down")
                time.sleep(2)
            helper("stop", resource["slot"], resource["id"])
            verify_image_parent(ROOT)
            verify_image_parent(ROOT / "images")
            candidate = ROOT / "images" / f"candidate-{source_sha[:12]}.qcow2"
            if candidate.exists() or candidate.is_symlink():
                raise RuntimeError("Exact-source candidate image already exists")
            private = ROOT / "images" / f"build-private-{source_sha[:12]}"
            if private.exists() or private.is_symlink():
                raise RuntimeError("Private build path occupied; no retry or overwrite")
            execute(["sudo", "-n", "mkdir", "--mode=0700", "--", str(private)])
            execute(["sudo", "-n", "chown", "root:runspindle-fleet", str(private)])
            execute(["sudo", "-n", "chmod", "0750", str(private)])
            verify_private_staging(private, fleet_group)
            if private.stat().st_dev != candidate.parent.stat().st_dev:
                raise RuntimeError("Private staging must share final image filesystem")
            temporary_candidate = private / "candidate.qcow2"
            execute(
                [
                    "sudo",
                    "-n",
                    "qemu-img",
                    "convert",
                    "-O",
                    "qcow2",
                    str(backend.slot(resource) / "disk.qcow2"),
                    str(temporary_candidate),
                ],
                timeout=600,
            )
            # Retained cloud/SSH originals make this a private artifact even
            # though its guest filesystem has root-only evidence directories.
            execute(
                [
                    "sudo",
                    "-n",
                    "chown",
                    "root:runspindle-fleet",
                    str(temporary_candidate),
                ]
            )
            execute(["sudo", "-n", "chmod", "0440", str(temporary_candidate)])
            verify_private_candidate(temporary_candidate, fleet_group)
            private_sha = digest(temporary_candidate)
            private_stamp = _backend._image_stamp(temporary_candidate.lstat())
        except BaseException as error:
            state.update(resource, "uncertain", error=str(error))
            raise

    try:
        # Never upgrade a shared flock or call root helpers while holding EX.
        # The exact source-bound preparation reservation protects the base and
        # intended candidate during the two lock transitions.
        with preparation_phase(
            state, resource, source_sha, publishing=True
        ) as resource:
            verify_build_source(source_sha, source_binding)
            verify_private_candidate(temporary_candidate, fleet_group)
            if (
                _backend._image_stamp(temporary_candidate.lstat()) != private_stamp
                or digest(temporary_candidate) != private_sha
            ):
                raise RuntimeError("Private candidate changed before publication")
            publish_private_candidate(temporary_candidate, candidate, fleet_group)
            manifest = {
                "sha256": digest(candidate),
                "candidate_path": str(candidate),
                "inputs": pins,
                "guest": manifest,
                "build_log_sha256": digest(log),
                "source_sha": source_sha,
                **source_binding,
            }
            if manifest["sha256"] != private_sha:
                raise RuntimeError(
                    "Published candidate differs from verified private bytes"
                )
            verify_build_source(source_sha, source_binding)
            path = state.directory / "candidate.json"
            if path.exists() or path.is_symlink():
                capture_file(path, state.directory, "candidate-before-build.json")
            manifest_receipt = capture_bytes(
                state.directory,
                f"candidate-{source_sha}.json",
                json.dumps(manifest, indent=2).encode(),
            )
            path.write_text(json.dumps(manifest, indent=2))
        with preparation_phase(state, resource, source_sha) as resource:
            verify_private_candidate(candidate, fleet_group)
            if (
                digest(candidate) != private_sha
                or json.loads(manifest_receipt.read_text()) != manifest
            ):
                raise RuntimeError(
                    "Published candidate or receipt changed before teardown"
                )
            retention = finish_preparation_guest(
                state,
                backend,
                resource,
                candidate,
                fleet_group,
                manifest,
                manifest_receipt,
                log,
                cfg["hosts"]["strix"]["minimum_disk_gib"],
            )
            state.update(
                resource,
                "destroyed",
                cleanup_verified=True,
                built_image_sha256=manifest["sha256"],
            )
            print(
                json.dumps(
                    {
                        "status": "candidate",
                        "image_sha256": manifest["sha256"],
                        "qualification": "pending",
                        "guest_retention": {
                            key: value
                            for key, value in retention.items()
                            if key not in {"resource_id", "candidate_sha256"}
                        },
                    }
                )
            )
    except BaseException as error:
        try:
            with state.lock():
                resource = current_reservation(state, resource)
                state.update(resource, "uncertain", error=str(error))
        except Exception as reconciliation:
            # The still-active reservation and source stay protected. Do not
            # mask the original fault or write without the mandatory locks.
            error.add_note(
                f"Preparation reconciliation incomplete: {type(reconciliation).__name__}"
            )
        raise


if __name__ == "__main__":
    main(sys.argv[1:])
