"""Uninstalled, one-shot issuer source for a scoped Strix custody transition.

The caller must hold the real exclusive custody lock and possess the exact
independently approved request digest. This module has no command-line or
service activation entrypoint. It never writes the original v1 bundle.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from .custody_coexistence import LIVE_V1, LIVE_V1_SHA256, V1_SNAPSHOT, verify_current_v1
from .custody_transition import SCOPE, canonical, digest, keys, parse, require
from .custody_transition_gate import require_scoped_job
from .image_maintenance import (
    ImageMaintenance, _HELD, _acl_free, _rename_noreplace, _trusted_parent, sha256_file,
)
from .ordinary_generation import _bundle_file, paths, verify_admission
from .stage_image import ReadOnlyStagingLedger, require_no_guest_processes


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _require_exclusive_root(maintenance):
    require(type(maintenance) is ImageMaintenance and os.geteuid() == maintenance.owner_uid,
            "issuer_owner")
    held = getattr(_HELD, "locks", {}).get((os.getpid(), str(maintenance.lock_path)))
    require(held is not None and held["exclusive"], "issuer_requires_exclusive_custody")
    require(maintenance.lock_path.resolve(strict=True) == maintenance.lock_path,
            "issuer_lock_alias")
    if not maintenance.test_only:
        require(maintenance.owner_uid == 0, "issuer_requires_root")
        source = Path(__file__).resolve(strict=True)
        require(source.is_relative_to(Path("/opt/runspindle-fleet/tools")), "issuer_untrusted_installation")
        _trusted_parent(source.parent, Path("/"), 0)
        info = source.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and not info.st_mode & 0o022 and _acl_free(source), "issuer_source_permissions")


def _read_request(maintenance, approved_sha256):
    require(digest(approved_sha256), "issuer_missing_reviewed_request")
    approved = maintenance.lock_path.parent / "dispatcher-transition-epoch3-approvals"
    _trusted_parent(approved, maintenance.trusted_root, maintenance.owner_uid,
                    include_ancestors=not maintenance.test_only)
    _, raw = _bundle_file(maintenance, approved / (approved_sha256 + ".json"), read=True)
    require(_sha(raw) == approved_sha256, "issuer_reviewed_request_changed")
    value = parse(raw, "issuer_request_format")
    keys(value, ("version scope epoch image_sha256 legacy_receipt_sha256 legacy_dispatcher_path "
                 "legacy_dispatcher_sha256 dispatcher_path dispatcher_sha256 state_source_path "
                 "state_source_sha256 verifier_sha256 issuer_sha256 writer_policy_sha256 "
                 "selector_sha256 job_cohort ledger_path manager_lock"), "issuer_request_fields")
    require(type(value["version"]) is int and value["version"] == 2 and value["scope"] == SCOPE
            and type(value["epoch"]) is int and value["epoch"] == 3, "issuer_request_scope")
    require(all(digest(value[k]) for k in (
        "image_sha256", "legacy_receipt_sha256", "legacy_dispatcher_sha256",
        "dispatcher_sha256", "state_source_sha256", "verifier_sha256",
        "issuer_sha256", "writer_policy_sha256", "selector_sha256",
    )), "issuer_request_digests")
    require(_sha(Path(__file__).read_bytes()) == value["issuer_sha256"], "issuer_source_sha")
    return value


def _source(name, expected):
    source = Path(name)
    require(source.is_absolute() and source.resolve(strict=True) == source, "issuer_source_alias")
    require(sha256_file(source) == expected, "issuer_source_drift")
    return source


@contextmanager
def _lock_manager(ledger, plan):
    require(type(ledger) is ReadOnlyStagingLedger, "issuer_wrong_ledger_type")
    directory = ledger.directory
    require(directory.is_absolute() and directory.resolve(strict=True) == directory
            and str(directory) == plan["ledger_path"], "issuer_ledger_not_reviewed")
    path = directory / "manager.lock"
    expected = plan["manager_lock"]
    keys(expected, "device inode uid gid mode", "issuer_manager_identity_fields")

    def stated(info):
        return {"device": info.st_dev, "inode": info.st_ino, "uid": info.st_uid,
                "gid": info.st_gid, "mode": stat.S_IMODE(info.st_mode)}

    def exact_stated(info):
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and canonical(stated(info)) == canonical(expected), "issuer_manager_lock_changed")

    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        exact_stated(os.fstat(fd))
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        exact_stated(path.lstat())
        yield
        exact_stated(path.lstat())
    finally:
        os.close(fd)


def _legacy(maintenance, ledger, plan):
    rows = ledger.all_resources()
    require(all(row["phase"] == "destroyed" for row in rows), "issuer_active_or_uncertain_resource")
    if not maintenance.test_only:
        require_no_guest_processes()
    image, manifest, receipt = paths(maintenance.lock_path.parent, plan["image_sha256"])
    verify_admission(maintenance, rows, image, plan["image_sha256"])
    _, raw = _bundle_file(maintenance, receipt, read=True)
    require(_sha(raw) == plan["legacy_receipt_sha256"], "issuer_original_receipt_changed")
    previous = parse(raw, "issuer_original_receipt_format")
    policy = maintenance.held_policy()
    require(policy["source_participants"]["dispatcher"] == plan["legacy_dispatcher_sha256"]
            and _sha(canonical(policy)) == previous["writer_policy_sha256"], "issuer_old_policy_drift")
    require(sha256_file(image) == plan["image_sha256"], "issuer_image_bytes_changed")
    previous_source = _source(plan["legacy_dispatcher_path"], plan["legacy_dispatcher_sha256"])
    if not maintenance.test_only:
        require(previous_source == V1_SNAPSHOT and plan["legacy_dispatcher_sha256"] == LIVE_V1_SHA256
                and maintenance.immutable_file(previous_source, 0, mode=0o440),
                "issuer_legacy_snapshot_not_reviewed")
        require(verify_current_v1(LIVE_V1, previous_source, LIVE_V1_SHA256) == previous_source.read_bytes(),
                "issuer_legacy_live_snapshot_mismatch")
    return previous, policy


def _compile(maintenance, ledger, plan):
    legacy, old_policy = _legacy(maintenance, ledger, plan)
    worker = _source(plan["dispatcher_path"], plan["dispatcher_sha256"])
    state = _source(plan["state_source_path"], plan["state_source_sha256"])
    require(worker != Path(plan["legacy_dispatcher_path"])
            and plan["dispatcher_sha256"] != plan["legacy_dispatcher_sha256"], "issuer_not_a_transition")
    here = Path(__file__).resolve().parent
    measured_verifier = _sha(canonical({
        name: sha256_file(here / name) for name in ("custody_transition.py", "custody_transition_gate.py")
    }))
    require(measured_verifier == plan["verifier_sha256"], "issuer_verifier_drift")
    # Only the independently reviewed dispatcher and transaction source may
    # differ; all existing writer participants and the shared lock are retained.
    candidate_policy = json.loads(canonical(old_policy))
    candidate_policy["source_participants"]["dispatcher"] = sha256_file(worker)
    candidate_policy["source_participants"]["state"] = sha256_file(state)
    policy_raw = canonical(candidate_policy)
    require(_sha(policy_raw) == plan["writer_policy_sha256"], "issuer_wrong_candidate_policy")
    cohort = plan["job_cohort"]
    require(type(cohort) is dict and isinstance(cohort.get("job_ids"), list)
            and bool(cohort["job_ids"]), "issuer_missing_job_cohort")
    keys(cohort, "repository run_id attempt workflow_id head_sha job_ids", "issuer_job_scope_fields")
    require(all(type(cohort[k]) is int and cohort[k] > 0 for k in ("run_id", "attempt", "workflow_id"))
            and isinstance(cohort["head_sha"], str) and len(cohort["head_sha"]) == 40
            and all(ch in "0123456789abcdef" for ch in cohort["head_sha"]), "issuer_job_scope_identity")
    for i in cohort["job_ids"]:
        require_scoped_job(cohort, {k: v for k, v in cohort.items() if k != "job_ids"} | {"id": i})
    candidate = {k: plan[k] for k in ("dispatcher_sha256", "verifier_sha256", "writer_policy_sha256")}
    record = canonical({
        "version": 2, "scope": SCOPE, "epoch": plan["epoch"],
        "predecessor": {
            "receipt_sha256": plan["legacy_receipt_sha256"],
            "dispatcher_sha256": plan["legacy_dispatcher_sha256"],
            "writer_policy_sha256": legacy["writer_policy_sha256"],
        },
        "candidate": candidate,
        "preserved": {key: legacy[key] for key in (
            "image_sha256", "image_identity", "manifest_sha256", "manifest_identity",
            "directory_identity", "custody_lock", "legacy_boundary",
        )},
    })
    selection = canonical({
        "epoch": plan["epoch"], "record_sha256": _sha(record),
        "legacy_receipt_sha256": plan["legacy_receipt_sha256"],
        "legacy_dispatcher_sha256": plan["legacy_dispatcher_sha256"],
        **candidate, "job_cohort": cohort,
    })
    require(_sha(selection) == plan["selector_sha256"], "issuer_selector_not_independently_reviewed")
    return {"writer-policy.json": policy_raw, "sha256-" + _sha(record) + ".json": record,
            "selection.json": selection}


def _seal_new(maintenance, path, data):
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        if not maintenance.test_only:
            os.fchown(stream.fileno(), maintenance.owner_uid, maintenance.group_gid)
        mode = 0o444 if maintenance.test_only else 0o440
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    maintenance.seal_file(path, maintenance.owner_uid, mode)
    _, readback = _bundle_file(maintenance, path, read=True)
    require(readback == data, "issuer_sealed_readback_mismatch")


def _fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_reviewed_transition(maintenance, ledger, approved_sha256):
    """Publish one inactive fixed candidate; no root activation pointer changes.

    A crash before the rename leaves an unselectable staged directory. A crash
    after it leaves a complete candidate, not active or authority to retry.
    """
    _require_exclusive_root(maintenance)
    plan = _read_request(maintenance, approved_sha256)
    parent = maintenance.lock_path.parent
    final = parent / "dispatcher-transition-epoch3"
    _trusted_parent(parent, maintenance.trusted_root, maintenance.owner_uid,
                    include_ancestors=not maintenance.test_only)
    with _lock_manager(ledger, plan):
        require(not final.exists() and not final.is_symlink(), "issuer_target_already_exists")
        content = _compile(maintenance, ledger, plan)
        staged = Path(tempfile.mkdtemp(prefix=".dispatcher-transition-inert-", dir=parent))
        if not maintenance.test_only:
            os.chown(staged, maintenance.owner_uid, maintenance.group_gid)
        staged.chmod(0o750)
        for name, data in content.items():
            _seal_new(maintenance, staged / name, data)
        _fsync_directory(staged)
        require(_read_request(maintenance, approved_sha256) == plan
                and _compile(maintenance, ledger, plan) == content, "issuer_pins_changed_after_staging")
        _rename_noreplace(staged, final)
        _fsync_directory(parent)
        for name, data in content.items():
            require(_bundle_file(maintenance, final / name, read=True)[1] == data,
                    "issuer_published_readback_changed")
    return plan["selector_sha256"]


def verify_original_rollback(maintenance, ledger, approved_sha256):
    """Confirm an explicit v1 fallback is still safe. Change no protected path."""
    _require_exclusive_root(maintenance)
    plan = _read_request(maintenance, approved_sha256)
    with _lock_manager(ledger, plan):
        _legacy(maintenance, ledger, plan)
    return plan["legacy_dispatcher_sha256"]
