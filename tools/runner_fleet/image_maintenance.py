"""Shared custody lock for sealed Strix images and their durable references.

Lock order is image custody (shared for guest references, exclusive for image
publication/removal), then manager.lock, then the SQLite transaction. The
production lock and policy are provisioned by the root custodian; this module
never creates or repairs either file.
"""

from __future__ import annotations

import fcntl
import ctypes
import grp
import hashlib
import json
import os
import re
import struct
import stat
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

ROOT = Path("/var/lib/runspindle-fleet")

PROTOCOL = "runspindle-image-maintenance"
VERSION = 1
LOCK_PATH = ROOT / "images" / ".image-maintenance.lock"
POLICY_PATH = ROOT / "images" / ".image-maintenance.json"
LOCK_BYTES_PREFIX = b"runspindle-image-maintenance-v1 "
SOURCE_PARTICIPANTS = {
    "fleet_cli": "../fleet.py",
    "image_maintenance": "image_maintenance.py",
    "state": "state.py",
    "manager": "manager.py",
    "backend": "backend.py",
    "retention": "retention.py",
    "build_image": "build_image.py",
    "candidate": "candidate.py",
    "service": "service.py",
    "single_probe": "single_probe.py",
    "host_helper": "host_helper.py",
    "archive_overlays": "archive_overlays.py",
    "stage_image": "stage_image.py",
    "ordinary_generation": "ordinary_generation.py",
}
EXTERNAL_PARTICIPANTS = frozenset(
    {"out-of-band-overlay-maintenance"}
)
_HELD = threading.local()


def _after_fork_child() -> None:
    held = getattr(_HELD, "locks", {})
    for row in held.values():
        try:
            os.close(row["fd"])
        except OSError:
            pass
    _HELD.locks = {}


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_child)


class ImageMaintenanceError(RuntimeError):
    """Image identity, writer coverage or reference custody is unproven."""


def sha256_file(path: Path) -> str:
    value = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ImageMaintenanceError("participant source is not a regular file")
        while chunk := os.read(descriptor, 1024 * 1024):
            value.update(chunk)
        after = os.fstat(descriptor)
        named = path.lstat()
        if _stamp(info) != _stamp(after) or _stamp(after) != _stamp(named):
            raise ImageMaintenanceError("participant source changed during check")
    finally:
        os.close(descriptor)
    return value.hexdigest()


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _rename_noreplace(source: Path, destination: Path) -> None:
    try:
        renameat2 = ctypes.CDLL(None, use_errno=True).renameat2
    except AttributeError as error:
        raise ImageMaintenanceError("atomic no-replace publication is unavailable") from error
    renameat2.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    renameat2.restype = ctypes.c_int
    result = renameat2(
        -100, os.fsencode(source), -100, os.fsencode(destination), 1
    )
    if result != 0:
        error_number = ctypes.get_errno()
        raise OSError(error_number, os.strerror(error_number), str(destination))


def _acl_free(path: Path) -> bool:
    try:
        return not ({"system.posix_acl_access", "system.posix_acl_default"} & set(os.listxattr(path)))
    except OSError as error:
        raise ImageMaintenanceError("image custody metadata unavailable") from error


def _immutable_regular(path: Path, owner_uid: int, *, mode: int = 0o400) -> bool:
    try:
        descriptor = os.open(
            path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
        )
        try:
            before = os.fstat(descriptor)
            flags = struct.unpack(
                "I", fcntl.ioctl(descriptor, 0x80086601, struct.pack("I", 0))
            )[0]
            after = os.fstat(descriptor)
            named = path.lstat()
            return (
                stat.S_ISREG(before.st_mode)
                and before.st_uid == owner_uid
                and stat.S_IMODE(before.st_mode) == mode
                and before.st_nlink == 1
                and flags & 0x00000010 != 0
                and _stamp(before) == _stamp(after) == _stamp(named)
                and _acl_free(path)
            )
        finally:
            os.close(descriptor)
    except (OSError, ValueError, struct.error):
        return False


def _trusted_parent(
    path: Path, root: Path, owner_uid: int, *, include_ancestors: bool = True
) -> None:
    path = Path(os.path.abspath(path))
    root = Path(os.path.abspath(root))
    try:
        relative = path.relative_to(root)
    except ValueError as error:
        raise ImageMaintenanceError("image custody path is outside its trusted root") from error
    chain = [root]
    if include_ancestors:
        ancestors = list(root.parents)
        chain = list(reversed(ancestors)) + chain
    current = root
    for part in relative.parts:
        current = current / part
        chain.append(current)
    for parent in chain:
        info = parent.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != owner_uid
            or info.st_mode & 0o022
            or not _acl_free(parent)
        ):
            raise ImageMaintenanceError("image custody parent is unsafe")


def source_fingerprints() -> dict[str, str]:
    here = Path(__file__).resolve().parent
    return {
        name: sha256_file((here / relative).resolve())
        for name, relative in SOURCE_PARTICIPANTS.items()
    }


class ImageMaintenance:
    """Validate one root-attested lock inode and hold its flock.

    ``test_root`` and alternate owner/group values are for disposable fixtures
    only. Production callers use ``production()`` and cannot choose paths.
    """

    def __init__(
        self,
        lock_path: Path,
        policy_path: Path,
        *,
        trusted_root: Path,
        owner_uid: int,
        group_gid: int,
        test_only: bool = False,
        source_root: Path | None = None,
    ) -> None:
        self.lock_path = Path(lock_path)
        self.policy_path = Path(policy_path)
        self.trusted_root = Path(trusted_root)
        self.owner_uid = owner_uid
        self.group_gid = group_gid
        self.test_only = test_only
        self.source_root = source_root or Path(__file__).resolve().parent

    @staticmethod
    def immutable_file(path: Path, owner_uid: int = 0, *, mode: int = 0o400) -> bool:
        return _immutable_regular(Path(path), owner_uid, mode=mode)

    @staticmethod
    def seal_file(path: Path, owner_uid: int, mode: int = 0o400) -> list[int]:
        """Set and verify FS_IMMUTABLE_FL after bytes and ownership are final."""
        path = Path(path)
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            before = os.fstat(fd)
            if (
                not stat.S_ISREG(before.st_mode)
                or before.st_uid != owner_uid
                or stat.S_IMODE(before.st_mode) != mode
                or before.st_nlink != 1
                or not _acl_free(path)
            ):
                raise ImageMaintenanceError("immutable sealing input custody differs")
            current = struct.unpack(
                "I", fcntl.ioctl(fd, 0x80086601, struct.pack("I", 0))
            )[0]
            if current & 0x00000010 == 0:
                fcntl.ioctl(
                    fd, 0x40086602, struct.pack("I", current | 0x00000010)
                )
            after = os.fstat(fd)
            named = path.lstat()
            observed = struct.unpack(
                "I", fcntl.ioctl(fd, 0x80086601, struct.pack("I", 0))
            )[0]
            if (
                observed & 0x00000010 == 0
                or _stamp(before)[:7] != _stamp(after)[:7]
                or after.st_uid != owner_uid
                or stat.S_IMODE(after.st_mode) != mode
                or after.st_nlink != 1
                or _stamp(after) != _stamp(named)
            ):
                raise ImageMaintenanceError("immutable sealing verification failed")
            return list(_stamp(after))
        except (OSError, ValueError, struct.error) as error:
            raise ImageMaintenanceError("filesystem immutable sealing failed") from error
        finally:
            os.close(fd)

    @classmethod
    def production(cls) -> "ImageMaintenance":
        try:
            group_gid = grp.getgrnam("runspindle-fleet").gr_gid
        except KeyError as error:
            raise ImageMaintenanceError("fleet lock group is unavailable") from error
        return cls(
            LOCK_PATH,
            POLICY_PATH,
            trusted_root=ROOT,
            owner_uid=0,
            group_gid=group_gid,
        )

    @classmethod
    def for_test(
        cls, root: Path, *, owner_uid: int, group_gid: int, source_root: Path | None = None
    ) -> "ImageMaintenance":
        root = Path(root)
        return cls(
            root / "images" / ".image-maintenance.lock",
            root / "images" / ".image-maintenance.json",
            trusted_root=root,
            owner_uid=owner_uid,
            group_gid=group_gid,
            test_only=True,
            source_root=source_root,
        )

    def _policy(self) -> dict[str, Any]:
        if not self.test_only and (
            self.lock_path != LOCK_PATH or self.policy_path != POLICY_PATH
        ):
            raise ImageMaintenanceError("production image custody path differs")
        _trusted_parent(
            self.policy_path.parent, self.trusted_root, self.owner_uid,
            include_ancestors=not self.test_only,
        )
        descriptor = -1
        try:
            descriptor = os.open(
                self.policy_path,
                os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.owner_uid
                or info.st_mode & 0o222
                or info.st_nlink != 1
                or not _acl_free(self.policy_path)
            ):
                raise ImageMaintenanceError("image custody policy is not sealed")
            chunks = []
            while chunk := os.read(descriptor, 65536):
                chunks.append(chunk)
                if sum(map(len, chunks)) > 65536:
                    raise ImageMaintenanceError("image custody policy size is invalid")
            payload = b"".join(chunks)
            if not payload or len(payload) > 65536:
                raise ImageMaintenanceError("image custody policy size is invalid")
            after = os.fstat(descriptor)
            named = self.policy_path.lstat()
            if _stamp(info) != _stamp(after) or _stamp(after) != _stamp(named):
                raise ImageMaintenanceError("image custody policy changed while reading")
            policy = json.loads(payload)
        except (OSError, ValueError, TypeError) as error:
            raise ImageMaintenanceError("image custody policy unavailable") from error
        finally:
            if descriptor >= 0:
                os.close(descriptor)
        required = {
            "protocol", "version", "lock_path", "lock_identity", "source_participants",
            "external_participants",
        }
        if not isinstance(policy, dict) or set(policy) != required:
            raise ImageMaintenanceError("image custody policy fields differ")
        if policy["protocol"] != PROTOCOL or type(policy["version"]) is not int or policy["version"] != VERSION:
            raise ImageMaintenanceError("image custody protocol version differs")
        if policy["lock_path"] != str(self.lock_path):
            raise ImageMaintenanceError("image custody lock path differs")
        expected_external = policy["external_participants"]
        if (
            not isinstance(expected_external, dict)
            or set(expected_external) != EXTERNAL_PARTICIPANTS
            or any(not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)
                   for value in expected_external.values())
        ):
            raise ImageMaintenanceError("external image writer coverage is incomplete")
        expected_sources = policy["source_participants"]
        if (
            not isinstance(expected_sources, dict)
            or set(expected_sources) != set(SOURCE_PARTICIPANTS) | {"dispatcher"}
        ):
            raise ImageMaintenanceError("source image writer coverage is incomplete")
        actual_sources = source_fingerprints()
        if any(expected_sources.get(key) != value for key, value in actual_sources.items()) or not re.fullmatch(
            r"[a-f0-9]{64}", expected_sources["dispatcher"]
        ):
            raise ImageMaintenanceError("image writer source fingerprints differ")
        return policy

    def _lock_identity(self, policy: dict[str, Any]) -> tuple[int, ...]:
        _trusted_parent(
            self.lock_path.parent, self.trusted_root, self.owner_uid,
            include_ancestors=not self.test_only,
        )
        try:
            info = self.lock_path.lstat()
            identity = policy["lock_identity"]
            if (
                not isinstance(identity, dict)
                or set(identity) != {"device", "inode", "uid", "gid", "mode", "sha256"}
                or not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.owner_uid
                or info.st_gid != self.group_gid
                or stat.S_IMODE(info.st_mode) != 0o660
                or info.st_nlink != 1
                or not _acl_free(self.lock_path)
                or identity["device"] != info.st_dev
                or identity["inode"] != info.st_ino
                or identity["uid"] != info.st_uid
                or identity["gid"] != info.st_gid
                or identity["mode"] != stat.S_IMODE(info.st_mode)
            ):
                raise ImageMaintenanceError("image custody lock identity differs")
            descriptor = os.open(
                self.lock_path,
                os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
            try:
                opened = os.fstat(descriptor)
                if _stamp(opened) != _stamp(info):
                    raise ImageMaintenanceError("image custody lock was replaced")
                data = os.read(descriptor, 257)
                after = os.fstat(descriptor)
                named = self.lock_path.lstat()
                if _stamp(after) != _stamp(info) or _stamp(named) != _stamp(info):
                    raise ImageMaintenanceError("image custody lock was replaced")
            finally:
                os.close(descriptor)
            if (
                not data.startswith(LOCK_BYTES_PREFIX)
                or hashlib.sha256(data).hexdigest() != identity["sha256"]
                or not re.fullmatch(rb"runspindle-image-maintenance-v1 [0-9a-f]{32}\n", data)
            ):
                raise ImageMaintenanceError("image custody lock identity is invalid")
            return _stamp(info)
        except (OSError, KeyError, TypeError) as error:
            raise ImageMaintenanceError("image custody lock unavailable") from error

    @contextmanager
    def locked(self, *, exclusive: bool, participant: str, participant_path: Path | None = None) -> Iterator[None]:
        key = (os.getpid(), str(self.lock_path))
        held = getattr(_HELD, "locks", None)
        if held is None:
            held = {}
            _HELD.locks = held
        existing = held.get(key)
        if existing is not None:
            if exclusive and not existing["exclusive"]:
                raise ImageMaintenanceError("image custody lock upgrade is forbidden")
            if participant == "dispatcher":
                expected = existing["policy"]["source_participants"]["dispatcher"]
                if participant_path is None or sha256_file(Path(participant_path)) != expected:
                    raise ImageMaintenanceError("dispatcher source is not attested")
            elif participant not in SOURCE_PARTICIPANTS:
                raise ImageMaintenanceError("unknown image custody participant")
            existing["depth"] += 1
            try:
                yield
            finally:
                existing["depth"] -= 1
            return
        policy = self._policy()
        if participant == "dispatcher":
            if participant_path is None:
                raise ImageMaintenanceError("dispatcher participant path is missing")
            expected = policy["source_participants"].get("dispatcher")
            if expected is None or sha256_file(Path(participant_path)) != expected:
                raise ImageMaintenanceError("dispatcher source is not attested")
        elif participant not in SOURCE_PARTICIPANTS:
            raise ImageMaintenanceError("unknown image custody participant")
        if not self.test_only and os.geteuid() != 0:
            try:
                groups = {os.getegid(), *os.getgroups()}
            except OSError as error:
                raise ImageMaintenanceError("image custody group membership unavailable") from error
            if self.group_gid not in groups:
                raise ImageMaintenanceError("image custody lock group is unavailable")
        stamp = self._lock_identity(policy)
        try:
            descriptor = os.open(
                self.lock_path,
                os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
        except OSError as error:
            raise ImageMaintenanceError("image custody lock cannot be opened") from error
        try:
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(descriptor, mode)
            opened = os.fstat(descriptor)
            named = self.lock_path.lstat()
            if _stamp(opened) != stamp or _stamp(named) != stamp:
                raise ImageMaintenanceError("image custody lock was replaced")
            data = os.pread(descriptor, 256, 0)
            if hashlib.sha256(data).hexdigest() != policy["lock_identity"]["sha256"]:
                raise ImageMaintenanceError("image custody lock contents changed")
            held[key] = {
                "fd": descriptor,
                "exclusive": exclusive,
                "depth": 1,
                "policy": policy,
                "stamp": stamp,
            }
            yield
            opened = os.fstat(descriptor)
            named = self.lock_path.lstat()
            if _stamp(opened) != stamp or _stamp(named) != stamp:
                raise ImageMaintenanceError("image custody lock changed during operation")
            data = os.pread(descriptor, 256, 0)
            if hashlib.sha256(data).hexdigest() != policy["lock_identity"]["sha256"]:
                raise ImageMaintenanceError("image custody lock contents changed")
        finally:
            entry = held.get(key)
            if entry is not None:
                entry["depth"] -= 1
                if entry["depth"] == 0:
                    held.pop(key, None)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    def held_policy(self) -> dict[str, Any]:
        entry = getattr(_HELD, "locks", {}).get((os.getpid(), str(self.lock_path)))
        if entry is None:
            raise ImageMaintenanceError("image custody operation lacks the shared lock")
        return entry["policy"]

    @staticmethod
    def image_reference(path: Path, sha256: str) -> dict[str, Any]:
        if not re.fullmatch(r"[a-f0-9]{64}", sha256):
            raise ImageMaintenanceError("image reference digest is invalid")
        image = Path(path)
        if not image.is_absolute() or image.is_symlink() or not image.is_file():
            raise ImageMaintenanceError("image reference path is unavailable")
        info = image.lstat()
        return {
            "version": VERSION,
            "path": str(image),
            "sha256": sha256,
            "identity": list(_stamp(info)),
            "state": "active",
        }

    def verify_references(
        self, resources: list[dict[str, Any]], path: Path, sha256: str, *, forbid_target: bool = True
    ) -> None:
        target = str(Path(path))
        for resource in resources:
            details = resource.get("details")
            if not isinstance(details, dict):
                raise ImageMaintenanceError("resource reference state is malformed")
            if (
                forbid_target
                and resource.get("phase") != "destroyed"
                and resource.get("repository") == "runspindle-platform"
                and resource.get("requested_job") == -2
            ):
                requested = details.get("requested_source")
                source = requested.get("head_sha") if isinstance(requested, dict) else None
                if not isinstance(source, str) or not re.fullmatch(r"[0-9a-f]{40}", source):
                    raise ImageMaintenanceError("active preparation source is unknown")
                if target == str(self.lock_path.parent / f"candidate-{source[:12]}.qcow2"):
                    raise ImageMaintenanceError("image is reserved by an active preparation")
            ref = details.get("image_reference_v1")
            if resource.get("phase") != "destroyed" and not isinstance(ref, dict):
                if details.get("host") == "macbook":
                    continue
                raise ImageMaintenanceError("active guest has an unknown image reference")
            if not isinstance(ref, dict):
                if resource.get("phase") == "destroyed" and details.get("image_reference_audit") is True:
                    continue
                raise ImageMaintenanceError("historical image reference is unknown")
            if ref.get("version") != VERSION or ref.get("state") not in ("active", "retained", "uncertain", "released"):
                raise ImageMaintenanceError("image reference version or state is invalid")
            if (
                set(ref) != {"version", "path", "sha256", "identity", "state"}
                or not isinstance(ref.get("path"), str)
                or not Path(ref["path"]).is_absolute()
                or not isinstance(ref.get("sha256"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", ref["sha256"])
                or not isinstance(ref.get("identity"), list)
                or len(ref["identity"]) != 9
                or any(type(value) is not int for value in ref["identity"])
            ):
                raise ImageMaintenanceError("image reference receipt is malformed")
            dependencies = details.get("image_retained_dependencies_v1")
            if ref["state"] == "retained" and not isinstance(dependencies, list):
                raise ImageMaintenanceError("retained image dependencies are unrecorded")
            if ref["state"] == "released" and (
                details.get("retention_custody_verified") is not True
                or dependencies != []
            ):
                raise ImageMaintenanceError("image reference release is unverified")
            if ref["state"] in ("active", "retained", "uncertain"):
                identity = ref.get("identity")
                try:
                    current = list(_stamp(Path(ref["path"]).lstat()))
                except (OSError, TypeError, KeyError) as error:
                    raise ImageMaintenanceError("referenced guest image disappeared") from error
                if current != identity:
                    raise ImageMaintenanceError("referenced guest image identity changed")
            for dependency in dependencies or []:
                original_fields = {
                    "overlay_path", "overlay_sha256", "overlay_identity",
                    "backing_path", "backing_sha256", "backing_identity",
                }
                archived_fields = original_fields | {
                    "archive_path", "archive_sha256", "archive_identity",
                    "receipt_path", "receipt_sha256", "receipt_identity",
                    "backing_ancestors",
                }
                if not isinstance(dependency, dict) or set(dependency) not in (
                    original_fields, archived_fields
                ):
                    raise ImageMaintenanceError("retained image dependency is malformed")
                if (
                    dependency.get("backing_path") != ref["path"]
                    or dependency.get("backing_sha256") != ref["sha256"]
                    or dependency.get("backing_identity") != ref["identity"]
                    or any(
                        not isinstance(dependency.get(key), str)
                        or not re.fullmatch(r"[a-f0-9]{64}", dependency[key])
                        for key in ("overlay_sha256", "backing_sha256")
                    )
                ):
                    raise ImageMaintenanceError("retained image backing receipt differs")
                archived = set(dependency) == archived_fields
                paths_to_check = [("backing_path", "backing_identity")]
                if not archived:
                    paths_to_check.insert(0, ("overlay_path", "overlay_identity"))
                else:
                    paths_to_check.insert(0, ("archive_path", "archive_identity"))
                    paths_to_check.insert(1, ("receipt_path", "receipt_identity"))
                    source_path = Path(dependency["overlay_path"])
                    try:
                        source_info = source_path.lstat()
                    except FileNotFoundError:
                        source_info = None
                    if source_info is not None:
                        if (
                            not stat.S_ISREG(source_info.st_mode)
                            or source_info.st_nlink != 1
                            or list(_stamp(source_info)) != dependency["overlay_identity"]
                            or sha256_file(source_path) != dependency["overlay_sha256"]
                        ):
                            raise ImageMaintenanceError("remaining source overlay identity changed")
                for path_key, identity_key in paths_to_check:
                    try:
                        dependency_path = Path(dependency[path_key])
                        if list(_stamp(dependency_path.lstat())) != dependency[identity_key]:
                            raise ImageMaintenanceError("retained disk identity changed or disappeared")
                        if (
                            not isinstance(dependency[identity_key], list)
                            or len(dependency[identity_key]) != 9
                            or any(type(value) is not int for value in dependency[identity_key])
                        ):
                            raise ImageMaintenanceError("retained disk identity receipt is malformed")
                        if path_key in ("overlay_path", "archive_path", "receipt_path") and not self.test_only:
                            trusted_root: Path | None
                            if path_key == "overlay_path":
                                trusted_root = self.trusted_root
                            else:
                                roots = (
                                    self.trusted_root,
                                    Path("/srv/builds/strix-overlay-retention"),
                                )
                                trusted_root = next(
                                    (
                                        root
                                        for root in roots
                                        if dependency_path.parent == root
                                        or dependency_path.parent.is_relative_to(root)
                                    ),
                                    None,
                                )
                                if trusted_root is None:
                                    raise ImageMaintenanceError("retained archive path is outside custody roots")
                            _trusted_parent(dependency_path.parent, trusted_root, self.owner_uid)
                            if not _immutable_regular(dependency_path, self.owner_uid):
                                raise ImageMaintenanceError("retained artifact lacks immutable root custody")
                    except (OSError, KeyError, TypeError) as error:
                        raise ImageMaintenanceError("retained disk identity is unavailable") from error
                if archived:
                    if any(
                        not isinstance(dependency.get(key), str)
                        or not re.fullmatch(r"[a-f0-9]{64}", dependency[key])
                        for key in ("archive_sha256", "receipt_sha256")
                    ):
                        raise ImageMaintenanceError("retained archive digests are malformed")
                    for key in ("archive_identity", "receipt_identity"):
                        identity = dependency.get(key)
                        if (
                            not isinstance(identity, list)
                            or len(identity) != 9
                            or any(type(value) is not int for value in identity)
                        ):
                            raise ImageMaintenanceError("retained archive identity is malformed")
                    try:
                        if sha256_file(Path(dependency["archive_path"])) != dependency["archive_sha256"]:
                            raise ImageMaintenanceError("retained overlay archive bytes changed")
                        if sha256_file(Path(dependency["receipt_path"])) != dependency["receipt_sha256"]:
                            raise ImageMaintenanceError("retained overlay receipt bytes changed")
                        receipt = json.loads(Path(dependency["receipt_path"]).read_bytes())
                        if (
                            not isinstance(receipt, dict)
                            or receipt.get("archive") != dependency["archive_path"]
                            or receipt.get("restored_sha256") != dependency["overlay_sha256"]
                            or receipt.get("original") != dependency["overlay_path"]
                            or receipt.get("backing", {}).get("base_path") != dependency["backing_path"]
                            or receipt.get("backing", {}).get("base_sha256") != dependency["backing_sha256"]
                        ):
                            raise ImageMaintenanceError("retained overlay receipt does not bind its backing")
                        ancestors = dependency["backing_ancestors"]
                        if not isinstance(ancestors, list):
                            raise ImageMaintenanceError("retained backing ancestry is malformed")
                        for ancestor in ancestors:
                            if (
                                not isinstance(ancestor, dict)
                                or set(ancestor) != {"path", "sha256", "identity"}
                                or not isinstance(ancestor["path"], str)
                                or not re.fullmatch(r"[a-f0-9]{64}", ancestor["sha256"])
                                or not isinstance(ancestor["identity"], list)
                                or list(_stamp(Path(ancestor["path"]).lstat())) != ancestor["identity"]
                                or sha256_file(Path(ancestor["path"])) != ancestor["sha256"]
                            ):
                                raise ImageMaintenanceError("retained backing ancestor changed")
                    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
                        if isinstance(error, ImageMaintenanceError):
                            raise
                        raise ImageMaintenanceError("retained overlay archive receipt is unavailable") from error
                if (
                    dependency["backing_path"] == target
                    and dependency["backing_sha256"] == sha256
                    and forbid_target
                ):
                    raise ImageMaintenanceError("image is still a retained disk backing")
            if ref.get("path") == target and ref.get("sha256") == sha256:
                if ref["state"] != "released" and forbid_target:
                    raise ImageMaintenanceError("image is referenced by a guest or retained disk")
                continue

    def prune_image(self, state: Any, path: Path, sha256: str) -> None:
        """Delete one unreferenced immutable image under the exclusive lock."""
        path = Path(path)
        if path.parent != self.lock_path.parent or not re.fullmatch(
            r"(?:candidate-[0-9a-f]{12}|sha256-[a-f0-9]{64})\.qcow2", path.name
        ):
            raise ImageMaintenanceError("unsupported image prune target")
        with self.locked(exclusive=True, participant="build_image"):
            self.verify_references(state.all_resources(), path, sha256)
            try:
                info = path.lstat()
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != self.owner_uid
                    or info.st_nlink != 1
                    or info.st_mode & 0o222
                    or sha256_file(path) != sha256
                ):
                    raise ImageMaintenanceError("image bytes or custody differ")
                path.unlink()
                directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError as error:
                raise ImageMaintenanceError("image prune failed; evidence retained") from error

    def publish_new(
        self, temporary: Path, destination: Path, sha256: str, *, participant: str
    ) -> None:
        """Publish a new full-digest image atomically without replacing a path."""
        from .ordinary_generation import paths

        temporary, destination = Path(temporary), Path(destination)
        generation_target, _, _ = paths(self.lock_path.parent, sha256)
        allowed_parent = destination.parent == self.lock_path.parent or (
            participant == "stage_image" and destination == generation_target
        )
        if (
            temporary.parent != destination.parent
            or not allowed_parent
            or destination.name != f"sha256-{sha256}.qcow2"
            or not re.fullmatch(r"[a-f0-9]{64}", sha256)
        ):
            raise ImageMaintenanceError("unsupported sealed image publication target")
        with self.locked(exclusive=True, participant=participant):
            _trusted_parent(
                destination.parent, self.trusted_root, self.owner_uid,
                include_ancestors=not self.test_only,
            )
            if destination.exists() or destination.is_symlink():
                raise ImageMaintenanceError("full-digest image destination already exists")
            info = temporary.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.owner_uid
                or info.st_nlink != 1
                or info.st_mode & 0o222
                or not _acl_free(temporary)
                or sha256_file(temporary) != sha256
            ):
                raise ImageMaintenanceError("temporary sealed image identity differs")
            _rename_noreplace(temporary, destination)
            directory_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
            if sha256_file(destination) != sha256:
                raise ImageMaintenanceError("published image verification failed")

    def publish_receipt_new(
        self, temporary: Path, destination: Path, sha256: str, *, participant: str
    ) -> None:
        """Publish one immutable, no-replace manifest or custody receipt."""
        temporary, destination = Path(temporary), Path(destination)
        if (
            temporary.parent != destination.parent
            or not destination.is_absolute()
            or not re.fullmatch(r"[a-f0-9]{64}", sha256)
        ):
            raise ImageMaintenanceError("unsupported receipt publication target")
        with self.locked(exclusive=True, participant=participant):
            if destination.exists() or destination.is_symlink():
                raise ImageMaintenanceError("receipt destination already exists")
            info = temporary.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != self.owner_uid
                or info.st_nlink != 1
                or info.st_mode & 0o222
                or not _acl_free(temporary)
                or sha256_file(temporary) != sha256
            ):
                raise ImageMaintenanceError("temporary receipt identity differs")
            _rename_noreplace(temporary, destination)
            fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            if sha256_file(destination) != sha256:
                raise ImageMaintenanceError("published receipt verification failed")


def require_production_policy() -> ImageMaintenance:
    maintenance = ImageMaintenance.production()
    # Validate before any Strix entry point takes a reservation or starts QEMU.
    maintenance._policy()
    return maintenance
