"""Additive Core successor issue-only escrow. No installed entrypoint or launcher."""
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import struct

_NO_ACL = {"system.posix_acl_access", "system.posix_acl_default"}
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_DIRECTORY = _READ | os.O_DIRECTORY
_LIMIT = 512 * 1024
_FILES = ("launcher.py", "worker.py", "custody.py", "host_helper.py", "issuer.py", "route.json")


class IssuanceRefused(ValueError):
    """Separate authority or a pinned artifact is absent; do not activate."""


def _need(value, reason):
    if not value:
        raise IssuanceRefused(reason)


def _pin(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _int(value):
    return type(value) is int and value > 0


def _canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def _read_json(data, keys):
    value = json.loads(data)
    _need(type(value) is dict and set(value) == keys and _canonical(value) == data,
          "noncanonical or out-of-schema approved object")
    return value


def _sha(data):
    return sha256(data).hexdigest()


@dataclass(frozen=True)
class ExternalIssuePins:
    """Deployment-owned, detached values; never reconstruct these from request bytes."""

    directory_device: int
    directory_inode: int
    publisher_lock_inode: int
    generation: int
    next_job_id: int
    approval_sha256: str
    policy_sha256: str
    preflight_sha256: str

    def __post_init__(self):
        _need(all(_int(x) for x in (self.directory_device, self.directory_inode, self.publisher_lock_inode,
                                    self.generation, self.next_job_id))
              and self.generation == 4 and all(_pin(x) for x in
                  (self.approval_sha256, self.policy_sha256, self.preflight_sha256)),
              "detached deployment pins are absent or not for the additive generation")


def _no_acl(fd):
    return not _NO_ACL.intersection(os.listxattr(fd))


def _check_dir(fd, *, uid, mode, device):
    value = os.fstat(fd)
    _need(stat.S_ISDIR(value.st_mode) and value.st_uid == uid and value.st_dev == device
          and stat.S_IMODE(value.st_mode) == mode and _no_acl(fd), "directory identity or mode differs")
    return value


def _open_dir(anchor_fd, name, *, uid, mode, device):
    value = os.open(name, _DIRECTORY, dir_fd=anchor_fd)
    try:
        _check_dir(value, uid=uid, mode=mode, device=device)
    except BaseException:
        os.close(value)
        raise
    return value


def _read_file(directory, name, *, uid, device, immutable):
    file = os.open(name, _READ, dir_fd=directory)
    with os.fdopen(file, "rb") as stream:
        start = os.fstat(file)
        _need(stat.S_ISREG(start.st_mode) and start.st_uid == uid and start.st_dev == device
              and start.st_nlink == 1 and 0 < start.st_size <= _LIMIT
              and stat.S_IMODE(start.st_mode) == 0o400 and _no_acl(file),
              "untrusted issuer input identity")
        if immutable:
            flags = struct.unpack("I", fcntl.ioctl(file, 0x80086601, struct.pack("I", 0)))[0]
            _need(flags & 0x10 != 0, "issuer input is not immutable")
        content = stream.read(_LIMIT+1)
        end = os.fstat(file)
        _need(len(content) == start.st_size and (end.st_mtime_ns, end.st_ctime_ns, end.st_size)
              == (start.st_mtime_ns, start.st_ctime_ns, start.st_size),
              "issuer input changed during read")
        return content


def _review(pins, policy_raw, approved_raw, preflight_raw, sources):
    _need((_sha(policy_raw), _sha(approved_raw), _sha(preflight_raw))
          == (pins.policy_sha256, pins.approval_sha256, pins.preflight_sha256),
          "detached approval/policy/preflight pin mismatch")
    policy = _read_json(policy_raw, {
        "generation", "previous_generation", "job_id", "job_name", "source_sha256",
        "previous_launcher_sha256", "previous_issuer_sha256", "issuer_sha256", "preflight_policy_sha256",
        "scope", "expected_e3_marker_sha256", "current_e3_marker_sha256",
    })
    _need(type(policy["generation"]) is int and policy["generation"] == pins.generation
          and type(policy["previous_generation"]) is int and policy["previous_generation"] == 3
          and type(policy["job_id"]) is int and policy["job_id"] == pins.next_job_id
          and policy["job_name"] == "validation / quality", "not exact additive quality scope")
    _need(all(_pin(policy[k]) for k in (
        "previous_launcher_sha256", "previous_issuer_sha256", "issuer_sha256",
        "preflight_policy_sha256", "expected_e3_marker_sha256", "current_e3_marker_sha256",
    )) and policy["expected_e3_marker_sha256"] == policy["current_e3_marker_sha256"],
          "old spent marker evidence differs")
    source = policy["source_sha256"]
    _need(type(source) is dict and source.keys() == set(_FILES) and sources.keys() == set(_FILES)
          and all(_pin(source[name]) and _sha(sources[name]) == source[name] for name in _FILES),
          "launcher/import closure does not match detached review")
    _need(policy["issuer_sha256"] == source["issuer.py"]
          and policy["issuer_sha256"] != policy["previous_issuer_sha256"]
          and source["launcher.py"] != policy["previous_launcher_sha256"],
          "cannot replay the previous issuer or launcher")
    approval = _read_json(approved_raw, {
        "kind", "generation", "job_id", "policy_sha256", "preflight_sha256",
        "launcher_sha256", "issuer_sha256",
    })
    wanted = {
        "kind": "external-core-successor-issue-only", "generation": pins.generation,
        "job_id": pins.next_job_id, "policy_sha256": pins.policy_sha256,
        "preflight_sha256": pins.preflight_sha256, "launcher_sha256": source["launcher.py"],
        "issuer_sha256": policy["issuer_sha256"],
    }
    _need(_canonical(approval) == _canonical(wanted), "external approval is not exact issue-only scope")
    pf = _read_json(preflight_raw, {
        "schema_version", "kind", "requires_external_authorization", "live_eligible",
        "full_run_green", "deferred_job_unresolved", "generation", "detached_policy_sha256",
        "read_only_snapshot_unix", "github_snapshot_unix", "scope",
        "next_review_job_id", "remaining_serial_job_ids", "deferred_job_id",
    })
    remaining = pf["remaining_serial_job_ids"]
    _need(pf["kind"] == "private-core-serial-preflight-no-authority"
          and type(pf["schema_version"]) is int and pf["schema_version"] == 1
          and pf["requires_external_authorization"] is True and pf["live_eligible"] is False
          and pf["full_run_green"] is False and pf["deferred_job_unresolved"] is True
          and type(pf["generation"]) is int and pf["generation"] == pins.generation
          and type(pf["next_review_job_id"]) is int and pf["next_review_job_id"] == pins.next_job_id
          and pf["detached_policy_sha256"] == policy["preflight_policy_sha256"]
          and type(remaining) is list and len(remaining) == 8 and all(_int(i) for i in remaining)
          and len(set(remaining)) == len(remaining) and remaining[0] == pins.next_job_id
          and _int(pf["deferred_job_id"]) and pf["deferred_job_id"] not in remaining
          and type(pf["scope"]) is dict and _canonical(pf["scope"]) == _canonical(policy["scope"]),
          "inert reviewed preflight disagrees; approval cannot substitute for observations")
    return {
        "kind": "private-core-successor-issued-escrow-no-launch-authority",
        "generation": pins.generation, "job_id": pins.next_job_id,
        "scope": policy["scope"], "issuer_sha256": policy["issuer_sha256"],
        "old_spent_sha256": policy["expected_e3_marker_sha256"], "source_sha256": source,
        "approval_sha256": pins.approval_sha256, "policy_sha256": pins.policy_sha256,
        "preflight_sha256": pins.preflight_sha256, "execution_authority": False,
    }


def _publish(releases, name, value, *, uid, device):
    raw = _canonical(value)
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                 0o400, dir_fd=releases)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(fd)
    os.fsync(releases)
    _need(_read_file(releases, name, uid=uid, device=device, immutable=False) == raw,
          "escrow write could not be verified; preserve and reconcile, never overwrite")
    return _sha(raw)


def issue_reviewed_release(anchor_fd, pins, independently_recheck, *, now_unix):
    """Unregistered root adapter. Publishes only issue escrow, never a selector or launch.

    The deployment must pin this module's entire imported closure and source
    identity, root-owned inputs and the observer before calling. It must also
    preserve the existing operational custody and manager locks. The observer
    confirms a fresh independent production snapshot, never returns approval.
    """
    _need(os.geteuid() == 0 and type(pins) is ExternalIssuePins and _int(now_unix)
          and callable(independently_recheck), "protected issuer requires an external root adapter")
    # No path supplied by the request. The independently pinned FD must name the
    # dedicated additive namespace and is never reopened by path.
    name = Path(os.readlink(f"/proc/self/fd/{anchor_fd}")).name
    _need(name == "core-successor-epoch4", "not the dedicated successor namespace")
    anchor = _check_dir(anchor_fd, uid=0, mode=0o700, device=pins.directory_device)
    _need(anchor.st_ino == pins.directory_inode, "detached namespace inode differs")
    opts = {"uid": 0, "device": pins.directory_device}
    lock = os.open("publisher.lock", os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=anchor_fd)
    try:
        identity = os.fstat(lock)
        _need(stat.S_ISREG(identity.st_mode) and identity.st_uid == 0 and identity.st_nlink == 1
              and stat.S_IMODE(identity.st_mode) == 0o600 and _no_acl(lock)
              and (identity.st_dev, identity.st_ino) == (pins.directory_device, pins.publisher_lock_inode),
              "wrong separately pinned publisher lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _locked_issue(anchor_fd, pins, independently_recheck, now_unix, opts)
    finally:
        os.close(lock)


def _locked_issue(anchor_fd, pins, independently_recheck, now_unix, opts):
    approvals = _open_dir(anchor_fd, "approvals", mode=0o500, **opts)
    try:
        source = _open_dir(anchor_fd, "source", mode=0o500, **opts)
        try:
            releases = _open_dir(anchor_fd, "escrow", mode=0o700, **opts)
            try:
                policy = _read_file(approvals, "policy.json", immutable=True, **opts)
                approved = _read_file(approvals, "issue-approval.json", immutable=True, **opts)
                preflight = _read_file(approvals, "preflight.json", immutable=True, **opts)
                closed = {file: _read_file(source, file, immutable=True, **opts) for file in _FILES}
                installed = os.stat("issuer.py", dir_fd=source, follow_symlinks=False)
                executing = os.stat(Path(__file__).resolve(strict=True), follow_symlinks=False)
                _need((installed.st_dev, installed.st_ino) == (executing.st_dev, executing.st_ino),
                      "running issuer source does not match the pinned installed closure")
                candidate = _review(pins, policy, approved, preflight, closed)
                now = independently_recheck()
                _need(type(now) is dict and set(now) == {"preflight_sha256", "observed_at_unix",
                                                       "e3_spent_sha256", "operational_locks_unchanged"}
                      and now["preflight_sha256"] == pins.preflight_sha256
                      and now["e3_spent_sha256"] == candidate["old_spent_sha256"]
                      and now["operational_locks_unchanged"] is True
                      and _int(now["observed_at_unix"]) and 0 <= now_unix-now["observed_at_unix"] <= 60,
                      "protected independent readback absent or stale")
                # The issuer in this module has no launch effect.
                return _publish(releases, f"issued-{pins.next_job_id}.json", candidate, **opts)
            finally:
                os.close(releases)
        finally:
            os.close(source)
    finally:
        os.close(approvals)
