"""Source-only v2 custody evidence reader shared by worker and reservation.

No bootstrap or issuer is installed by this module. The selector hash must
come from an independent, reviewed root-owned activation record. The v1
maintenance backend still validates the original bundle and references.
"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from .custody_transition import (
    AdmissionProof, ReviewedSelection, SCOPE, TransitionRejected, canonical, digest, keys, parse,
    require, verify_reservation_transition, verify_worker_transition,
)
from .image_maintenance import ImageMaintenance, _trusted_parent, sha256_file
from .ordinary_generation import _bundle_file, paths, verify_admission


def job_identity(job, run_id, workflow_id, repository):
    if repository == "runspindle-core":
        repository = "newdarwindev/runspindle-core"
    return {"id": job.get("id"), "run_id": run_id, "attempt": job.get("run_attempt"),
            "workflow_id": workflow_id, "head_sha": job.get("head_sha"),
            "repository": repository}


def require_scoped_job(cohort, job):
    keys(cohort, "repository run_id attempt workflow_id head_sha job_ids", "job_scope_fields")
    keys(job, "repository run_id attempt workflow_id head_sha id", "selected_job_scope_fields")
    ids = cohort["job_ids"]
    require(type(ids) is list and 1 <= len(ids) <= 32
            and all(type(i) is int and i > 0 for i in ids)
            and sorted(set(ids)) == ids, "job_scope_cohort")
    require(cohort["repository"] == "newdarwindev/runspindle-core"
            and type(job["id"]) is int and job["id"] in ids
            and all(canonical(job[k]) == canonical(cohort[k]) for k in (
                "repository", "run_id", "attempt", "workflow_id", "head_sha",
            )), "job_outside_reviewed_scope")
    return {key: value for key, value in job.items() if key != "repository"}


@dataclass(frozen=True)
class ScopedProof:
    selector_sha256: str
    admission: AdmissionProof


@dataclass(frozen=True)
class TransitionGate:
    # The executing dispatcher and custody-support transaction source are both
    # measured. These paths must be fixed by the reviewed worker/bootstrap.
    dispatcher: Path
    state_source: Path
    expected_selector_sha256: str

    def _snapshot(self, maintenance, rows, image, image_sha, job):
        require(type(maintenance) is ImageMaintenance, "wrong_custody_backend")
        policy = maintenance.held_policy()
        require(digest(self.expected_selector_sha256), "missing_trusted_selector")
        image, image_sha = Path(image), image_sha
        exact, manifest, receipt = paths(maintenance.lock_path.parent, image_sha)
        require(image == exact and image.resolve(strict=True) == image, "transition_image_alias")
        verify_admission(maintenance, rows, image, image_sha)
        records = maintenance.lock_path.parent / "dispatcher-transition-epoch3"
        _trusted_parent(records, maintenance.trusted_root, maintenance.owner_uid,
                        include_ancestors=not maintenance.test_only)
        root_path = records / "selection.json"
        _, selector = _bundle_file(maintenance, root_path, read=True)
        require(hashlib.sha256(selector).hexdigest() == self.expected_selector_sha256,
                "active_selector_changed")
        selection = parse(selector, "active_selector_format")
        keys(selection, "epoch record_sha256 legacy_receipt_sha256 legacy_dispatcher_sha256 dispatcher_sha256 verifier_sha256 writer_policy_sha256 job_cohort", "active_selector_fields")
        job = require_scoped_job(selection["job_cohort"], job)
        require(selection.get("epoch") == 3, "not_the_epoch3_namespace")
        selected = ReviewedSelection(**{k: v for k, v in selection.items() if k != "job_cohort"})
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
            return ScopedProof(self.expected_selector_sha256, verify_worker_transition(*facts))

    def reservation(self, state, image, image_sha, state_source, job, proof):
        require(Path(state_source) == self.state_source, "reserve_source_changed")
        require(type(proof) is ScopedProof and proof.selector_sha256 == self.expected_selector_sha256,
                "worker_selector_drift")
        try:
            facts = self._snapshot(state.image_maintenance, state.all_resources(), image, image_sha, job)
        except (OSError, KeyError, TypeError) as error:
            raise TransitionRejected("transition_evidence_unavailable") from error
        return verify_reservation_transition(proof.admission, *facts)
