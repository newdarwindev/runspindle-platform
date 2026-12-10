"""Offline v2 custody contract for an exact reviewed Strix transition.

This module does not seal files, take locks, dispatch, or authorize on its own.
Both callers must obtain evidence afresh under the canonical custody lock.
"""

from dataclasses import dataclass
import hashlib
import json
import re


SCHEMA = 2
SCOPE = "strix-ordinary-serial"
MAX_RECORD = 65536
HEX = re.compile(r"[a-f0-9]{64}")
SHA = re.compile(r"[a-f0-9]{40}")


class TransitionRejected(ValueError):
    """An unverified or changed transition cannot authorize admission."""


def sha256(payload):
    return hashlib.sha256(payload).hexdigest()


def canonical(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def require(condition, reason):
    if not condition:
        raise TransitionRejected(reason)


def keys(record, expected, reason):
    require(type(record) is dict and set(record) == set(expected.split()), reason)


def integer(value, low=0):
    return type(value) is int and value >= low


def digest(value):
    return type(value) is str and HEX.fullmatch(value) is not None


def parse(raw, reason):
    require(type(raw) is bytes and 1 <= len(raw) <= MAX_RECORD, reason)
    try:
        value = json.loads(raw)
        # Noncanonical data, duplicate keys, NaN and partial publications fail closed.
        require(canonical(value) == raw, reason)
    except (ValueError, TypeError, RecursionError) as error:
        raise TransitionRejected(reason) from error
    return value


@dataclass(frozen=True)
class ReviewedSelection:
    """Selection obtained from the current root-approved, independent epoch pin."""

    epoch: int
    record_sha256: str
    legacy_receipt_sha256: str
    legacy_dispatcher_sha256: str
    dispatcher_sha256: str
    verifier_sha256: str
    writer_policy_sha256: str


@dataclass(frozen=True)
class AdmissionProof:
    """Carry worker context to a fresh reservation check, not a capability token."""

    epoch: int
    record_sha256: str
    job: tuple


def _stamp(value):
    return type(value) is list and len(value) == 9 and all(integer(v) for v in value)


def _legacy(value):
    keys(value, "version namespace image_sha256 directory_identity custody_lock writer_policy_sha256 legacy_boundary image_identity manifest_identity manifest_sha256", "legacy_fields")
    require(type(value["version"]) is int and value["version"] == 1
            and value["namespace"] == "ordinary-generation-v1", "legacy_version")
    require(all(digest(value[k]) for k in ("image_sha256", "writer_policy_sha256", "manifest_sha256")), "legacy_digests")
    require(_stamp(value["image_identity"]) and _stamp(value["manifest_identity"]), "legacy_file_stamps")
    directory = value["directory_identity"]
    require(type(directory) is list and len(directory) == 5 and all(integer(x) for x in directory), "legacy_directory")
    lock = value["custody_lock"]
    keys(lock, "device inode uid gid mode sha256", "legacy_lock_fields")
    require(integer(lock["inode"], 1) and all(integer(lock[k]) for k in ("device", "uid", "gid", "mode")) and digest(lock["sha256"]), "legacy_lock")
    boundary = value["legacy_boundary"]
    keys(boundary, "count created_through identity_sha256", "legacy_boundary_fields")
    require(integer(boundary["count"]) and type(boundary["created_through"]) in (int, float)
            and 0 <= boundary["created_through"] < float("inf") and digest(boundary["identity_sha256"]),
            "legacy_boundary")


def verify_worker_transition(selection, raw_transition, raw_legacy_receipt, observed, job):
    """Evaluate exact source and protected generation under fresh worker evidence.

    The future custody adapter must independently verify the legacy bundle's seal,
    read active pointer/records from canonical paths without aliases, measure the
    image and source bytes, and enforce the existing writer/reference policies.
    """
    require(type(selection) is ReviewedSelection and integer(selection.epoch, 1), "selection_epoch")
    require(all(digest(v) for k, v in vars(selection).items() if k != "epoch"), "selection_digests")
    require(type(raw_transition) is bytes and 1 <= len(raw_transition) <= MAX_RECORD
            and sha256(raw_transition) == selection.record_sha256, "active_record_bytes")
    require(type(raw_legacy_receipt) is bytes and 1 <= len(raw_legacy_receipt) <= MAX_RECORD
            and sha256(raw_legacy_receipt) == selection.legacy_receipt_sha256, "legacy_receipt_bytes")
    transition = parse(raw_transition, "active_record_format")
    legacy = parse(raw_legacy_receipt, "legacy_receipt_format")
    _legacy(legacy)
    keys(transition, "version scope epoch predecessor candidate preserved", "transition_fields")
    require(type(transition["version"]) is int and transition["version"] == SCHEMA
            and transition["scope"] == SCOPE
            and integer(transition["epoch"], 1) and transition["epoch"] == selection.epoch, "transition_epoch_or_scope")
    predecessor = {
        "receipt_sha256": selection.legacy_receipt_sha256,
        "dispatcher_sha256": selection.legacy_dispatcher_sha256,
        "writer_policy_sha256": legacy["writer_policy_sha256"],
    }
    candidate = {
        "dispatcher_sha256": selection.dispatcher_sha256,
        "verifier_sha256": selection.verifier_sha256,
        "writer_policy_sha256": selection.writer_policy_sha256,
    }
    require(transition["predecessor"] == predecessor, "predecessor_mismatch")
    require(transition["candidate"] == candidate, "candidate_mismatch")
    require(selection.dispatcher_sha256 != selection.legacy_dispatcher_sha256, "not_a_dispatcher_transition")
    unchanged = {key: legacy[key] for key in (
        "image_sha256", "image_identity", "manifest_sha256", "manifest_identity",
        "directory_identity", "custody_lock", "legacy_boundary",
    )}
    require(canonical(transition["preserved"]) == canonical(unchanged), "protected_input_drift")
    # Exact evidence comparison catches aliases and different epochs/paths. File
    # ownership, lock possession, reference custody and real hashing are adapter
    # responsibilities; record JSON is never a substitute for that evidence.
    expected = {
        "epoch": selection.epoch,
        "scope": SCOPE,
        "predecessor": predecessor,
        "candidate": candidate,
        "preserved": unchanged,
        "image_path": f"/var/lib/runspindle-fleet/images/ordinary-generation-v1/sha256-{legacy['image_sha256']}/sha256-{legacy['image_sha256']}.qcow2",
        "serial_slots": 1,
    }
    try:
        require(type(observed) is dict and canonical(observed) == canonical(expected), "observed_custody_drift")
    except (ValueError, TypeError, RecursionError) as error:
        raise TransitionRejected("observed_custody_drift") from error
    keys(job, "id run_id attempt workflow_id head_sha", "job_fields")
    require(all(integer(job[k], 1) for k in ("id", "run_id", "attempt", "workflow_id"))
            and type(job["head_sha"]) is str and SHA.fullmatch(job["head_sha"]) is not None, "job_identity")
    return AdmissionProof(selection.epoch, selection.record_sha256, tuple(sorted(job.items())))


def verify_reservation_transition(worker_proof, selection, raw_transition, raw_legacy_receipt, observed, job):
    """Recheck independently; no reuse of a worker check or partial fallback."""
    fresh = verify_worker_transition(selection, raw_transition, raw_legacy_receipt, observed, job)
    require(type(worker_proof) is AdmissionProof and fresh == worker_proof, "worker_reservation_drift")
    return fresh
