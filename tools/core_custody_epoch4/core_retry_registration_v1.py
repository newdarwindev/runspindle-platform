"""Unregistered, versioned retry bridge. Never selected by ordinary/V1 paths."""
from dataclasses import dataclass

from tools.runner_fleet.backend import VerifiedImageReceipt

from .core_retry_evidence import need
from .core_retry_gate_v1 import WorkerProof
from .core_retry_hooks_v1 import ClosedRetryHooks
from .core_retry_observer_v1 import CORE

SHORT = "runspindle-core"


def _job(job):
    need(type(job) is dict and job.get("repository") in (CORE, SHORT)
         and type(job.get("id")) is int and job["id"] > 0,
         "wrong job at versioned entry point")
    return job | {"repository": CORE}


def _bound_job(job, details):
    row = _job(job)
    need(type(row.get("run_id")) is int and row["run_id"] == details.get("run_id")
         and isinstance(row.get("head_sha"), str)
         and isinstance(row.get("head_branch"), str),
         "dispatcher source is not the durable reservation source")
    return row | {"retry_dispatch_v1": {
        "run_id": row["run_id"], "head": row["head_sha"], "branch": row["head_branch"],
        "workflow_id": details.get("workflow_id"), "image": details.get("image_sha256"),
    }}


@dataclass(frozen=True)
class RetryRegistration:
    hooks: ClosedRetryHooks
    receipt: VerifiedImageReceipt

    def _require_context(self, state, details):
        need(type(self.hooks) is ClosedRetryHooks and type(self.receipt) is VerifiedImageReceipt
             and getattr(state, "ordinary_custody_transition", None) is None
             and self.receipt.test_only is False and type(details) is dict and details.get("image_path") == str(self.receipt.path)
             and details.get("image_sha256") == self.receipt.sha256,
             "retry registration differs from original image or custody path")
        self.receipt.check_identity()

    def worker(self, state, job, details):
        self._require_context(state, details)
        return self.hooks.worker_preview(state, _bound_job(job, details))

    def custody_context(self, state):
        backend = getattr(state, "image_maintenance", None)
        need(backend is not None and getattr(backend, "test_only", None) is False
             and getattr(state, "image_maintenance_mode", None) == "shared",
             "shared protected custody backend required")
        return backend.locked(exclusive=False, participant="state")

    def reservation(self, state, job, details, proof):
        self._require_context(state, details)
        need(type(proof) is WorkerProof, "versioned worker proof missing")
        return self.hooks.reservation_in_state(state, _bound_job(job, details), proof)


def reserve_versioned(state, registration, job, details):
    """Worker-side caller, after existing image selection and preflight.

    This never builds a VM or invokes the ordinary path if a gate fails.
    """
    need(type(registration) is RetryRegistration, "retry route is not registered")
    observed = _job(job)
    proof = registration.worker(state, observed, details)
    # Keep the established short repository ledger identity and current 2-slot
    # budget; the new transaction independently enforces one eligible job.
    return state.reserve(observed | {"repository": SHORT}, capacity=2, details=details,
                         ordinary_retry=registration, ordinary_retry_proof=proof)
