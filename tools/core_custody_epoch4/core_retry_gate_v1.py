"""Ordinary Core retry v1 adapter. Not registered in the live launcher.

The configured source must authenticate authority and normalize two separate
GET/readback snapshots. There is deliberately no built-in authority provider.
"""
from dataclasses import dataclass
from hashlib import sha256

from .core_retry_evidence import (
    Evidence, VerifiedScope, canonical, digest, need,
    require_reservation_evidence, worker_evidence,
)


@dataclass(frozen=True)
class AuthenticatedRead:
    # Signed, stable grant identifier; not supplied by GitHub or the worker.
    grant_sha256: str
    scope: VerifiedScope
    snapshot: dict


@dataclass(frozen=True)
class WorkerProof:
    grant_sha256: str
    evidence: Evidence


class RetryGateV1:
    def __init__(self, *, worker_source=None, reservation_source=None):
        self.worker_source = worker_source
        self.reservation_source = reservation_source

    def _read(self, source, state, job):
        need(callable(self.worker_source) and callable(self.reservation_source)
             and self.worker_source != self.reservation_source,
             "independent authenticated sources are required")
        read = source(state, job)
        need(type(read) is AuthenticatedRead and digest(read.grant_sha256)
             and type(read.scope) is VerifiedScope and type(read.snapshot) is dict,
             "authenticated retry grant unavailable")
        need(type(job) is dict and job.get("repository") == "newdarwindev/runspindle-core"
             and type(job.get("id")) is int and job["id"] == read.snapshot.get("chosen_job_id"),
             "dispatcher job differs from independently selected job")
        return read

    def worker(self, state, job):
        read = self._read(self.worker_source, state, job)
        return WorkerProof(read.grant_sha256, worker_evidence(read.scope, **read.snapshot))

    def reservation(self, state, job, proof):
        """Called inside State.reserve's existing custody + BEGIN IMMEDIATE.

        Caller must insert the resource in that same transaction. No nested
        transaction, separate ledger, automatic rollback of committed claims,
        or recovery by clearing the ledger.
        """
        need(state.db.in_transaction, "reservation must share the fleet transaction")
        need(type(proof) is WorkerProof, "worker evidence unavailable")
        need(not state.active(), "serial retry capacity is occupied")
        read = self._read(self.reservation_source, state, job)
        need(read.grant_sha256 == proof.grant_sha256, "authenticated grant changed")
        evidence = require_reservation_evidence(read.scope, proof.evidence, **read.snapshot)
        scope = read.scope
        scope_id = sha256(canonical(vars(scope))).hexdigest()
        stem = "ordinary-core-retry-v1"
        grant_key = f"{stem}:grant:{read.grant_sha256}"
        attempt_key = f"{stem}:attempt:{scope.repository_id}:{scope.run_id}:{scope.attempt}"
        old_grant = state.get(grant_key)
        old_attempt = state.get(attempt_key)
        binding = {"grant": read.grant_sha256, "scope": scope_id}
        need((old_grant is None and old_attempt is None)
             or (old_grant == binding and old_attempt == binding),
             "grant or attempt has already been bound to different authority")
        keys = (f"{attempt_key}:logical:{evidence.logical_name}",
                f"{stem}:job:{scope.repository_id}:{evidence.job_id}")
        need(all(state.get(key) is None for key in keys), "retry job already reserved")
        if old_grant is None:
            for key in (grant_key, attempt_key):
                state.db.execute("INSERT INTO control VALUES (?,?)", (key, canonical(binding).decode()))
        record = binding | {"job_id": evidence.job_id, "logical_name": evidence.logical_name,
                            "evidence_sha256": evidence.snapshot_sha256}
        for key in keys:
            state.db.execute("INSERT INTO control VALUES (?,?)", (key, canonical(record).decode()))
        return record
