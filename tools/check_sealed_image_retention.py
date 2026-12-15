#!/usr/bin/env python3
"""Read-only preflight: verify the active guest pins and reject reclaim of them."""

import argparse
import json
import os
import re
import stat
from hashlib import file_digest
from pathlib import Path
from typing import TypedDict


class PinResult(TypedDict):
    sha256: str
    status: str


class RetentionResult(TypedDict):
    status: str
    pins: dict[str, PinResult]
    protected_reclaim_targets: list[str]


IMAGE_NAME = re.compile(r"candidate-[a-f0-9]{12}\.qcow2\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")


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
        # A same-device/inode alias of an image is protected as well.
        try:
            fd = os.open(image, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            status = "missing"
        except OSError:
            status = "unreadable"
        else:
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o222:
                    status = "not_sealed"
                elif file_digest(stream, "sha256").hexdigest() != digest:
                    status = "digest_mismatch"
                else:
                    current = image.lstat()
                    stable = os.path.samestat(info, current) and (
                        info.st_mode,
                        info.st_size,
                        info.st_mtime_ns,
                        info.st_ctime_ns,
                    ) == (
                        current.st_mode,
                        current.st_size,
                        current.st_mtime_ns,
                        current.st_ctime_ns,
                    )
                    status = "verified" if stable else "changed"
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
