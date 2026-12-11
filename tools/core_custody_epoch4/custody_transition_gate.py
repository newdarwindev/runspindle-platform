"""Additive E4 issue-scoped custody evidence for worker and reservation.

No bootstrap or issuer is installed by this module. The selector hash must
come from an independent, reviewed root-owned activation record. The v1
maintenance backend still validates the original bundle and references.
"""
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path

from tools.strix_core_serial_route import REPOSITORY as CORE_REPOSITORY

from .custody_transition import (
    AdmissionProof, ReviewedSelection, SCOPE, TransitionRejected, canonical, digest, keys, parse,
    require, verify_reservation_transition, verify_worker_transition,
)
from .image_maintenance import ImageMaintenance, _trusted_parent, sha256_file
from .ordinary_generation import _bundle_file, paths, verify_admission

AUTHORITY_GENERATION = 4
AUTHORITY_NAMESPACE = "dispatcher-transition-epoch4"
_PREDECESSOR_NAMESPACE = "dispatcher-transition-epoch3"


def job_identity(job, run_id, workflow_id, repository):
    if repository == "runspindle-core":
        repository = CORE_REPOSITORY
    return {"id": job.get("id"), "run_id": run_id, "attempt": job.get("run_attempt"),
            "workflow_id": workflow_id, "head_sha": job.get("head_sha"),
            "repository": repository}


def require_scoped_job(cohort, job):
    keys(cohort, "repository run_id attempt workflow_id head_sha job_ids", "job_scope_fields")
    keys(job, "repository run_id attempt workflow_id head_sha id", "selected_job_scope_fields")
    ids = cohort["job_ids"]
    require(type(ids) is list and len(ids) == 1
            and all(type(i) is int and i > 0 for i in ids)
            and sorted(set(ids)) == ids, "job_scope_cohort")
    require(cohort["repository"] == CORE_REPOSITORY
            and type(job["id"]) is int and job["id"] in ids
            and all(canonical(job[k]) == canonical(cohort[k]) for k in (
                "repository", "run_id", "attempt", "workflow_id", "head_sha",
            )), "job_outside_reviewed_scope")
    return {key: value for key, value in job.items() if key != "repository"}


@dataclass(frozen=True)
class ScopedProof:
    selector_sha256: str
    admission: AdmissionProof
    claim_sha256: str


@dataclass
class TransitionGate:
    # The executing dispatcher and custody-support transaction source are both
    # measured. These paths must be fixed by the reviewed worker/bootstrap.
    dispatcher: Path
    state_source: Path
    expected_selector_sha256: str
    previous_selector_sha256: str
    launch_approval_sha256: str
    request_sha256: str
    approved_job_id: int
    _claim_sha256: str | None = field(default=None, init=False, repr=False)

    def __post_init__(self):
        require(all(digest(x) for x in (
            self.expected_selector_sha256,self.previous_selector_sha256,
            self.launch_approval_sha256,self.request_sha256,
        )) and self.expected_selector_sha256 != self.previous_selector_sha256
            and type(self.approved_job_id) is int and self.approved_job_id > 0, "invalid independently pinned E4 authority")

    def accept_authenticated_ack(self, request_sha256, claim_sha256):
        """Called only by the pinned worker immediately after authenticated ACK."""
        require(self._claim_sha256 is None and request_sha256 == self.request_sha256
                and digest(claim_sha256), "missing or repeated exact E4 claim")
        self._claim_sha256=claim_sha256

    def _require_claim(self, job):
        require(digest(self._claim_sha256) and type(job) is dict
                and type(job.get("id")) is int and job["id"] == self.approved_job_id,
                "no durable claim for exact E4 job")

    def _snapshot(self, maintenance, rows, image, image_sha, job):
        require(type(maintenance) is ImageMaintenance, "wrong_custody_backend")
        policy = maintenance.held_policy()
        require(digest(self.expected_selector_sha256), "missing_trusted_selector")
        image, image_sha = Path(image), image_sha
        exact, manifest, receipt = paths(maintenance.lock_path.parent, image_sha)
        require(image == exact and image.resolve(strict=True) == image, "transition_image_alias")
        verify_admission(maintenance, rows, image, image_sha)
        predecessor_dir = maintenance.lock_path.parent / _PREDECESSOR_NAMESPACE
        _trusted_parent(predecessor_dir, maintenance.trusted_root, maintenance.owner_uid,
                        include_ancestors=not maintenance.test_only)
        _, old_raw = _bundle_file(maintenance, predecessor_dir / "selection.json", read=True)
        require(hashlib.sha256(old_raw).hexdigest() == self.previous_selector_sha256,
                "immutable predecessor provenance changed")
        previous = parse(old_raw, "previous_selector_format")
        require(type(previous.get("epoch")) is int and previous["epoch"] == 3,
                "predecessor evidence is not E3")
        records = maintenance.lock_path.parent / AUTHORITY_NAMESPACE
        _trusted_parent(records, maintenance.trusted_root, maintenance.owner_uid,
                        include_ancestors=not maintenance.test_only)
        root_path = records / "selection.json"
        _, selector = _bundle_file(maintenance, root_path, read=True)
        require(hashlib.sha256(selector).hexdigest() == self.expected_selector_sha256,
                "active_selector_changed")
        selection = parse(selector, "active_selector_format")
        keys(selection, "epoch record_sha256 legacy_receipt_sha256 legacy_dispatcher_sha256 dispatcher_sha256 verifier_sha256 writer_policy_sha256 job_cohort predecessor_selector_sha256 launch_approval_sha256", "active_selector_fields")
        self._require_claim(job)
        job = require_scoped_job(selection["job_cohort"], job)
        require(type(selection["epoch"]) is int and selection["epoch"] == AUTHORITY_GENERATION
                and selection["predecessor_selector_sha256"] == self.previous_selector_sha256
                and selection["launch_approval_sha256"] == self.launch_approval_sha256
                and selection["legacy_receipt_sha256"] == previous.get("legacy_receipt_sha256")
                and selection["legacy_dispatcher_sha256"] == previous.get("legacy_dispatcher_sha256")
                and selection["record_sha256"] != previous.get("record_sha256"),
                "E4 selector or preserved E3 provenance differs")
        selected = ReviewedSelection(**{k: v for k, v in selection.items() if k not in (
            "job_cohort", "predecessor_selector_sha256", "launch_approval_sha256",
        )})
        require(digest(selected.record_sha256), "active_record_name")
        _, record = _bundle_file(maintenance, records / ("sha256-" + selected.record_sha256 + ".json"), read=True)
        _, legacy_raw = _bundle_file(maintenance, receipt, read=True)
        legacy = parse(legacy_raw, "original_receipt_format")
        for source in (self.dispatcher, self.state_source):
            require(source.is_absolute() and source.resolve(strict=True) == source,
                    "transition_source_alias")
        candidate_dispatcher = sha256_file(self.dispatcher)
        # Both the lock-side reader and the format validator are part of the
        # reviewed verifier implementation, not an unbound helper import.
        here = Path(__file__).resolve()
        verifier_hash = hashlib.sha256(canonical({
            here.name: sha256_file(here),
            "custody_transition.py": sha256_file(here.with_name("custody_transition.py")),
        })).hexdigest()
        _, candidate_policy_raw = _bundle_file(maintenance, records / "writer-policy.json", read=True)
        candidate_policy = parse(candidate_policy_raw, "candidate_writer_policy_format")
        expected_policy = json.loads(canonical(policy))
        expected_policy["source_participants"]["dispatcher"] = candidate_dispatcher
        expected_policy["source_participants"]["state"] = sha256_file(self.state_source)
        require(canonical(candidate_policy) == canonical(expected_policy),
                "candidate_writer_coverage_differs")
        observed = {
            "epoch": selected.epoch,
            "scope": SCOPE,
            "predecessor": {
                "receipt_sha256": hashlib.sha256(legacy_raw).hexdigest(),
                "dispatcher_sha256": policy["source_participants"]["dispatcher"],
                "writer_policy_sha256": hashlib.sha256(canonical(policy)).hexdigest(),
            },
            "candidate": {
                "dispatcher_sha256": candidate_dispatcher,
                "verifier_sha256": verifier_hash,
                "writer_policy_sha256": hashlib.sha256(candidate_policy_raw).hexdigest(),
            },
            "preserved": {key: legacy[key] for key in (
                "image_sha256", "image_identity", "manifest_sha256", "manifest_identity",
                "directory_identity", "custody_lock", "legacy_boundary",
            )},
            # The physical path was independently verified against the current
            # backend above: fixture roots are mapped onto the stable name.
            "image_path": str(paths(Path("/var/lib/runspindle-fleet/images"), image_sha)[0]),
            "serial_slots": 1,
        }
        return selected, record, legacy_raw, observed, job

    def worker(self, state, image, image_sha, dispatcher, job):
        require(Path(dispatcher) == self.dispatcher, "executing_dispatcher_changed")
        maintenance = state.image_maintenance
        require(type(maintenance) is ImageMaintenance, "custody_backend_missing")
        with maintenance.locked(exclusive=False, participant="state"):
            facts = self._snapshot(maintenance, state.all_resources(), image, image_sha, job)
            return ScopedProof(self.expected_selector_sha256, verify_worker_transition(*facts), self._claim_sha256)

    def reservation(self, state, image, image_sha, state_source, job, proof):
        require(Path(state_source) == self.state_source, "reserve_source_changed")
        require(type(proof) is ScopedProof and proof.selector_sha256 == self.expected_selector_sha256
                and proof.claim_sha256 == self._claim_sha256,
                "worker_selector_drift")
        try:
            facts = self._snapshot(state.image_maintenance, state.all_resources(), image, image_sha, job)
        except (OSError, KeyError, TypeError) as error:
            raise TransitionRejected("transition_evidence_unavailable") from error
        return verify_reservation_transition(proof.admission, *facts)
