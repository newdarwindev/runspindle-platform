"""Deterministic *model* of post-canary serial release; never an execution adapter."""
from dataclasses import dataclass, field
from hashlib import sha256
import re

_GUEST_MEMORY_BYTES = 7 * (1 << 30)
_RUNTIME_SECONDS = 1500


class ModelRefused(ValueError):
    """Safety contract rejected a modeled input; inspect evidence, never retry it."""


def _check(ok, message):
    if not ok:
        raise ModelRefused(message)


def _digest(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _id(value):
    return type(value) is int and value > 0


@dataclass(frozen=True)
class PinnedModelRelease:
    """Synthetic pins supplied by a fixture, not read from any installed system."""

    generation: int
    previous_generation: int
    release_sha256: str
    canonical_inputs_sha256: str
    completed_canary: int
    deferred_job: int
    jobs: tuple[tuple[int, str], ...]
    memory_limit_bytes: int = _GUEST_MEMORY_BYTES
    runtime_seconds: int = _RUNTIME_SECONDS
    max_parallel: int = 1

    def __post_init__(self):
        _check(_id(self.previous_generation) and _id(self.generation)
               and self.previous_generation >= 3 and self.generation > self.previous_generation,
               "not an additive reviewed generation")
        _check(_digest(self.release_sha256) and _digest(self.canonical_inputs_sha256),
               "release or independently pinned input digest missing")
        _check(_id(self.completed_canary) and _id(self.deferred_job)
               and self.completed_canary != self.deferred_job, "invalid prior or deferred job")
        _check(type(self.jobs) is tuple and len(self.jobs) == 8, "exact eight-job model scope required")
        _check(all(type(item) is tuple and len(item) == 2 and _id(item[0])
                   and type(item[1]) is str and item[1] for item in self.jobs), "invalid cohort item")
        ids = [item[0] for item in self.jobs]
        _check(len(set(ids)) == len(ids) and self.completed_canary not in ids
               and self.deferred_job not in ids and self.jobs[0][1] == "validation / quality",
               "guarded order changed or excluded job included")
        _check(self.max_parallel == 1 and type(self.max_parallel) is int
               and self.memory_limit_bytes == _GUEST_MEMORY_BYTES
               and type(self.memory_limit_bytes) is int and self.runtime_seconds == _RUNTIME_SECONDS
               and type(self.runtime_seconds) is int, "prior cap/lifetime/serial bound changed")


@dataclass(frozen=True)
class ModelInputs:
    """Fixture representation of separate externally verified observations."""

    installed_inputs_sha256: str
    protected_approval_sha256: str
    expected_next_job: int
    exact_queue_unassigned: bool
    independently_verified_prior_prefix: bool
    idle_and_capacity_verified: bool


@dataclass(frozen=True)
class ModelWorkerProof:
    """Fixture representation of the same worker and both still-held locks."""

    pid: int
    custody_owner_pid: int
    manager_owner_pid: int
    challenge_sha256: str
    reviewed_kernel_peer: bool
    exact_lock_identities: bool


@dataclass(frozen=True)
class ModelOutcome:
    """Fixture representation of independent receiver/host readback."""

    job_id: int
    claim_sha256: str
    assigned_runner_id: int
    ledger_runner_id: int
    conclusion: str
    exact_identity: bool
    guest_stopped: bool
    guest_payload_disposed: bool
    runner_registration_removed: bool
    sealed_custody_verified: bool


@dataclass
class SerialSuccessorSimulation:
    """In-memory transition fixture: no network, files, privileges or dispatcher."""

    release: PinnedModelRelease
    historical_spent: frozenset[int]
    halted: bool = field(default=False, init=False)
    _claims: dict[int, str] = field(default_factory=dict, init=False)
    _passed: list[int] = field(default_factory=list, init=False)
    _runners: set[int] = field(default_factory=set, init=False)
    _active: tuple[int, str] | None = field(default=None, init=False)

    def __post_init__(self):
        _check(type(self.release) is PinnedModelRelease and type(self.historical_spent) is frozenset
               and all(_id(item) for item in self.historical_spent), "invalid simulation scope")
        _check({self.release.completed_canary, self.release.deferred_job} <= self.historical_spent
               and not (self.historical_spent & {item[0] for item in self.release.jobs}),
               "spent marker absent or approved cohort overlaps spent attempts")

    @property
    def claims(self):
        return tuple(sorted(self._claims.items()))

    @property
    def completed(self):
        return tuple(self._passed)

    @property
    def next_review_job(self):
        if self.halted or self._active is not None or len(self._passed) == len(self.release.jobs):
            return None
        return self.release.jobs[len(self._passed)][0]

    def request_digest(self, job_id):
        _check(_id(job_id) and job_id == self.next_review_job, "out-of-order model job")
        # The fixture input digest represents exact reviewed scope AND observed installed identities.
        scope = f"fixture-only:{self.release.generation}:{self.release.release_sha256}:" \
                f"{self.release.canonical_inputs_sha256}:{job_id}"
        return sha256(scope.encode("ascii")).hexdigest()

    def model_claim(self, job_id, fresh, worker):
        """Simulate the atomic claim AFTER authorization and lock proof."""
        try:
            request = self.request_digest(job_id)
            _check(type(fresh) is ModelInputs and type(worker) is ModelWorkerProof,
                   "required fresh evidence missing")
            _check(fresh.protected_approval_sha256 == self.release.release_sha256
                   and fresh.installed_inputs_sha256 == self.release.canonical_inputs_sha256,
                   "separately approved release or installed inputs differ")
            _check(type(fresh.expected_next_job) is int and fresh.expected_next_job == job_id
                   and all(flag is True for flag in (
                       fresh.exact_queue_unassigned, fresh.independently_verified_prior_prefix,
                       fresh.idle_and_capacity_verified,
                   )), "next queue job or previous custody is unverified")
            _check(_id(worker.pid) and _id(worker.custody_owner_pid) and _id(worker.manager_owner_pid)
                   and worker.custody_owner_pid == worker.manager_owner_pid == worker.pid
                   and worker.challenge_sha256 == request and worker.reviewed_kernel_peer is True
                   and worker.exact_lock_identities is True, "same worker lock proof is absent")
            _check(job_id not in self.historical_spent and job_id not in self._claims,
                   "no retry of any spent job")
            claim = sha256(f"fixture-only:spent:{request}".encode("ascii")).hexdigest()
            self._claims[job_id] = claim
            self._active = (job_id, claim)
            return claim
        except ModelRefused:
            self.halted = True
            raise

    def model_readback(self, outcome):
        """No next job unless the prior assignment, pass, and full teardown match."""
        try:
            _check(not self.halted and self._active is not None and type(outcome) is ModelOutcome,
                   "no active reviewed model claim")
            _check(_id(outcome.job_id) and self._active == (outcome.job_id, outcome.claim_sha256),
                   "readback is for another claim")
            _check(_id(outcome.assigned_runner_id) and _id(outcome.ledger_runner_id)
                   and outcome.assigned_runner_id == outcome.ledger_runner_id
                   and outcome.assigned_runner_id not in self._runners and outcome.exact_identity is True,
                   "assignment drift or runner reused")
            _check(outcome.conclusion == "success", "workload failed or unresolved")
            _check(all(flag is True for flag in (
                outcome.guest_stopped, outcome.guest_payload_disposed,
                outcome.runner_registration_removed, outcome.sealed_custody_verified
            )), "independent teardown incomplete")
            self._runners.add(outcome.assigned_runner_id)
            self._passed.append(outcome.job_id)
            self._active = None
        except ModelRefused:
            self.halted = True
            raise

    def model_interrupt(self):
        """A missing ACK/result never clears a spent claim or opens the next job."""
        self.halted = True
