#!/usr/bin/env python3
"""Read-only preflight: verify the active guest pins and reject reclaim of them."""

import argparse
import json
import os
import re
import stat
import subprocess
from hashlib import file_digest
from pathlib import Path
from typing import Any, TypedDict


class PinResult(TypedDict):
    sha256: str
    status: str


class RetentionResult(TypedDict):
    status: str
    pins: dict[str, PinResult]
    protected_reclaim_targets: list[str]


class MountRecord(TypedDict):
    device: str
    root: Path
    mountpoint: Path
    options: set[str]


SourceSnapshot = tuple[Path, os.stat_result]


IMAGE_NAME = re.compile(r"candidate-[a-f0-9]{12}\.qcow2\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
MOUNT_ESCAPE = re.compile(r"\\([0-7]{3})")


def mount_inventory() -> list[MountRecord]:
    """Return decoded mountinfo records needed to bind a file mount to a source path."""
    records: list[MountRecord] = []
    for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines():
        halves = line.split(" - ", 1)
        fields = halves[0].split()
        if len(fields) < 6:
            raise ValueError("invalid mount inventory")
        root = MOUNT_ESCAPE.sub(lambda m: chr(int(m[1], 8)), fields[3])
        mountpoint = MOUNT_ESCAPE.sub(lambda m: chr(int(m[1], 8)), fields[4])
        records.append(
            {
                "device": fields[2],
                "root": Path(root),
                "mountpoint": Path(mountpoint),
                "options": set(fields[5].split(",")),
            }
        )
    return records


def file_mount_options(image: Path) -> set[str] | None:
    # A stacked mount could hide another image source that would be omitted
    # from the protected reclaim inventory, even if all layers are read-only.
    matches = [
        row["options"] for row in mount_inventory() if row["mountpoint"] == image
    ]
    return matches[0] if len(matches) == 1 else (set() if matches else None)


def bind_mount_source_matches(image: Path, source: Path) -> bool:
    """Verify mountinfo's filesystem root is the exact declared source dentry."""
    records = mount_inventory()
    targets = [row for row in records if row["mountpoint"] == image]
    if len(targets) != 1:
        return False
    source_mounts = [
        row
        for row in records
        if source == row["mountpoint"] or row["mountpoint"] in source.parents
    ]
    if not source_mounts:
        return False
    longest = max(len(row["mountpoint"].parts) for row in source_mounts)
    source_mounts = [
        row for row in source_mounts if len(row["mountpoint"].parts) == longest
    ]
    if len(source_mounts) != 1:
        return False
    target, source_mount = targets[0], source_mounts[0]
    try:
        relative = source.relative_to(source_mount["mountpoint"])
    except ValueError:
        return False
    expected_root = source_mount["root"] / relative
    return (
        target["device"] == source_mount["device"] and target["root"] == expected_root
    )


def verify_bind_source(
    image: Path, source_value: object, protected: set[Path]
) -> tuple[str, SourceSnapshot | None]:
    options = file_mount_options(image)
    if source_value is None:
        return ("verified" if options is None else "unlisted_bind_source"), None
    if not isinstance(source_value, str):
        return "invalid_bind_source", None
    source = Path(source_value)
    if not source.is_absolute() or source.resolve() != source or source == image:
        return "invalid_bind_source", None
    protected.add(source)
    if options is None or "ro" not in options:
        return "bind_source_not_readonly_mounted", None
    source_stat = source.lstat()
    if (
        not stat.S_ISREG(source_stat.st_mode)
        or source_stat.st_mode & 0o222
        or not source.samefile(image)
        or not bind_mount_source_matches(image, source)
    ):
        return "bind_source_mismatch", None
    return "verified", (source, source_stat)


def bind_source_unchanged(snapshot: SourceSnapshot, image: Path) -> bool:
    source, before = snapshot
    after = source.lstat()
    options = file_mount_options(image)
    return (
        options is not None
        and "ro" in options
        and source.samefile(image)
        and bind_mount_source_matches(image, source)
        and os.path.samestat(before, after)
        and (before.st_mode, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        == (after.st_mode, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
    )


def inspect_local_image(
    image: Path, driver: str, expected_stat: os.stat_result | None = None
) -> dict[str, Any]:
    # Force a local file driver and disable automatic backing traversal. Every
    # backing path is checked before opening it; remote protocols never run.
    fd = os.open(image, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        current = os.fstat(stream.fileno())

        def fields(x: os.stat_result) -> tuple[int, int, int, int]:
            return (x.st_mode, x.st_size, x.st_mtime_ns, x.st_ctime_ns)

        if not stat.S_ISREG(current.st_mode) or current.st_mode & 0o222:
            raise ValueError("unsealed image during inspection")
        if expected_stat is not None and (
            not os.path.samestat(expected_stat, current)
            or fields(expected_stat) != fields(current)
        ):
            raise ValueError("image changed before inspection")
        if driver == "qcow2":
            # QEMU's qcow2 header contract: v3 incompatible flags at bytes72..79.
            # Reject external data files before QEMU can open a header-named file.
            # https://www.qemu.org/docs/master/interop/qcow2.html#header
            header = stream.read(104)
            if len(header) < 72 or header[:4] != b"QFI\xfb":
                raise ValueError("invalid qcow2 header")
            version = int.from_bytes(header[4:8], "big")
            if version not in (2, 3) or (
                version == 3
                and (len(header) < 104 or int.from_bytes(header[72:80], "big") & ~24)
            ):
                raise ValueError("unsupported qcow2 features")
        # QEMU opens this already-checked inode, even if the pathname is
        # replaced while the subprocess starts. The final snapshot catches
        # the replacement before the preflight can report success.
        spec = "json:" + json.dumps(
            {
                "driver": driver,
                "file": {
                    "driver": "file",
                    "filename": f"/proc/self/fd/{stream.fileno()}",
                },
                **({"backing": None} if driver == "qcow2" else {}),
            }
        )
        value = subprocess.run(
            ["qemu-img", "info", "--output=json", spec],
            capture_output=True,
            text=True,
            timeout=20,
            check=True,
            pass_fds=(stream.fileno(),),
        )
    if len(value.stdout) > 1024 * 1024:
        raise ValueError("oversized image metadata")
    row = json.loads(value.stdout)
    if not isinstance(row, dict) or row.get("format") != driver:
        raise ValueError("unexpected image driver")
    return row


def sealed_digest(image: Path, expected: str) -> str:
    try:
        fd = os.open(image, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_mode & 0o222:
            return "not_sealed"
        if file_digest(stream, "sha256").hexdigest() != expected:
            return "digest_mismatch"
        after = image.lstat()

        def fields(x: os.stat_result) -> tuple[int, int, int, int]:
            return (x.st_mode, x.st_size, x.st_mtime_ns, x.st_ctime_ns)

        return (
            "verified"
            if os.path.samestat(before, after) and fields(before) == fields(after)
            else "changed"
        )


def verify_chain(
    store: Path, image: Path, digest: str, backing_pins: object, protected: set[Path]
) -> str:
    if not isinstance(backing_pins, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) or not DIGEST.fullmatch(v)
        for k, v in backing_pins.items()
    ):
        raise ValueError("invalid backing pin inventory")
    seen: set[Path] = set()
    snapshots: dict[Path, os.stat_result] = {}
    driver = "qcow2"
    expected = digest
    used_pins: set[str] = set()
    top_image = image
    while True:
        protected.add(image)
        if image in seen or len(seen) >= 32:
            return "backing_cycle_or_depth"
        seen.add(image)
        # All backing bytes must belong to this explicitly selected store.
        # Symlink parents and protocol strings are rejected before QEMU opens.
        if not image.is_absolute() or image.parent != store or image.resolve() != image:
            return "unsafe_backing_path"
        # Only the top image has a manifest field for a file bind source.
        # A mounted backing path could hide another source from reclaim checks.
        if image != top_image and file_mount_options(image) is not None:
            return "unlisted_backing_bind_source"
        try:
            snapshots[image] = image.lstat()
        except FileNotFoundError:
            return "missing"
        status = sealed_digest(image, expected)
        if status != "verified":
            return status
        row = inspect_local_image(image, driver, snapshots[image])
        format_specific = row.get("format-specific", {})
        if not isinstance(format_specific, dict):
            return "unsupported_image_layout"
        data = format_specific.get("data", {})
        if not isinstance(data, dict):
            return "unsupported_image_layout"
        if row.get("dirty-flag") or data.get("corrupt") or data.get("data-file"):
            return "unsupported_image_layout"
        if "backing-filename" not in row:
            break
        backing = row["backing-filename"]
        if not isinstance(backing, str) or not backing or ":" in backing:
            return "unsafe_backing_path"
        image = Path(backing)
        if not image.is_absolute():
            image = store / image
        protected.add(image)
        next_digest = backing_pins.get(str(image))
        if next_digest is None:
            return "unpinned_backing_image"
        expected = next_digest
        used_pins.add(str(image))
        next_driver = row.get("backing-filename-format")
        if next_driver not in ("qcow2", "raw"):
            return "unsupported_backing_format"
        driver = next_driver
    if used_pins != set(backing_pins):
        return "unused_backing_pin"
    for path, before in snapshots.items():
        if path != top_image and file_mount_options(path) is not None:
            return "backing_mount_changed"
        after = path.lstat()
        if not os.path.samestat(before, after) or (
            before.st_mode,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (after.st_mode, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            return "changed"
    return "verified"


def check(store: Path, manifests: list[Path], remove: list[Path]) -> RetentionResult:
    store = store.resolve(strict=True)
    rows: dict[str, PinResult] = {}
    protected: set[Path] = set()
    for manifest in manifests:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        image = Path(data["candidate_path"])
        digest = data["sha256"]
        if (
            image.parent != store
            or not IMAGE_NAME.fullmatch(image.name)
            or not DIGEST.fullmatch(digest)
            or image.name in rows
        ):
            raise ValueError("invalid or duplicate active image pin")
        protected.add(image)
        try:
            status, source_snapshot = verify_bind_source(
                image, data.get("bind_source_path"), protected
            )
            if status == "verified":
                status = verify_chain(
                    store, image, digest, data.get("backing_images", {}), protected
                )
            if status == "verified":
                if source_snapshot is not None:
                    status = (
                        "verified"
                        if bind_source_unchanged(source_snapshot, image)
                        else "bind_source_changed"
                    )
                elif file_mount_options(image) is not None:
                    status = "mount_changed"
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            status = "chain_unverified"
        rows[image.name] = {"sha256": digest, "status": status}
    collisions = []
    for entry in remove:
        entry = entry.absolute()
        resolved = entry.resolve()
        if (
            any(resolved == image or resolved in image.parents for image in protected)
            or entry in protected
            or any(
                image.exists() and entry.exists() and entry.samefile(image)
                for image in protected
            )
        ):
            collisions.append(entry.name)
    ok = (
        bool(rows)
        and not collisions
        and all(row["status"] == "verified" for row in rows.values())
    )
    return {
        "status": "verified" if ok else "blocked",
        "pins": rows,
        "protected_reclaim_targets": collisions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", required=True, type=Path)
    parser.add_argument("--pin", required=True, action="append", type=Path)
    parser.add_argument("--reclaim-target", action="append", type=Path, default=[])
    args = parser.parse_args()
    result: RetentionResult | dict[str, str]
    try:
        result = check(args.store, args.pin, args.reclaim_target)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        result = {"status": "blocked", "reason": "invalid_or_unreadable_inventory"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "verified" else 78


if __name__ == "__main__":
    raise SystemExit(main())
