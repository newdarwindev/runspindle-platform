"""Compile a private, inert serial preflight from externally anchored read-only inputs."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import re

from tools import core_post_canary_review as reviews

_GIB = 1 << 30
_REQUIRED_ROLES = (
    "candidate_successor_issuer", "candidate_successor_launcher", "core_worker",
    "custody_verifier", "host_helper", "route_policy",
)


def _need(ok, reason):
    if not ok:
        raise reviews.ReviewRefused(reason)


def _valid_sha(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _integer(value, minimum):
    return type(value) is int and value >= minimum


def _bytes(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


@dataclass(frozen=True)
class AnchoredPolicy:
    """Private scope pins. The caller must verify the detached policy hash."""

    scope: reviews.ReviewScope
    generation: int
    previous_generation: int
    previous_launcher_sha256: str
    previous_issuer_sha256: str
    source_sha256: tuple[tuple[str, str], ...]
    storage_identity_sha256: str
    min_root_bytes: int
    min_fleet_bytes: int
    min_pool_bytes: int
    min_memory_bytes: int

    def __post_init__(self):
        _need(type(self.scope) is reviews.ReviewScope, "exact reviewed scope missing")
        _need(_integer(self.previous_generation, 3)
              and _integer(self.generation, self.previous_generation + 1), "old generation cannot replay")
        _need(self.scope.guard == {"max_parallel": 1, "memory_limit_bytes": 7*_GIB,
                                  "runtime_max_seconds": 1500}, "serial guard changed")
        _need(len(self.scope.cohort) == 9 and self.scope.cohort[1][1] == "validation / quality",
              "reviewed nine-job cohort or first successor job changed")
        _need(all(_valid_sha(p) for p in (
            self.previous_launcher_sha256, self.previous_issuer_sha256, self.storage_identity_sha256
        )), "historical or storage identity pins unavailable")
        _need(type(self.source_sha256) is tuple and all(
            type(p) is tuple and len(p) == 2 and type(p[0]) is str and _valid_sha(p[1])
            for p in self.source_sha256), "verified source pins missing")
        _need(tuple(key for key, _ in self.source_sha256) == _REQUIRED_ROLES,
              "launcher, issuer or other reviewed closure pin absent/duplicate")
        pins = dict(self.source_sha256)
        _need(pins["candidate_successor_launcher"] != self.previous_launcher_sha256
              and pins["candidate_successor_issuer"] != self.previous_issuer_sha256,
              "previous generation cannot be reused as successor")
        floor = 46*_GIB + 3*_GIB//4
        _need(_integer(self.min_root_bytes, 30*_GIB) and _integer(self.min_fleet_bytes, floor)
              and _integer(self.min_pool_bytes, floor) and _integer(self.min_memory_bytes, 13*_GIB),
              "reviewed resource floors weakened")

    @property
    def exact_sha256(self):
        return sha256(_bytes(asdict(self))).hexdigest()


@dataclass(frozen=True)
class ObservedHost:
    """Values from independent read-only observers, not instructions or grants."""

    observed_at_unix: int
    root_free_bytes: int
    fleet_free_bytes: int
    pool_free_bytes: int
    memory_available_bytes: int
    pool_mode: str
    pool_metadata_basis_points: int
    storage_identity_sha256: str
    active_guest_count: int
    active_reservations: int
    uncertain_custody_count: int
    manager_lock_free: bool
    custody_lock_free: bool
    successor_roots_absent: bool
    observed_guard: dict


def _check_host(policy, state, now_unix):
    _need(type(state) is ObservedHost and _integer(state.observed_at_unix, 1)
          and _integer(now_unix, 1) and 0 <= now_unix - state.observed_at_unix <= 60,
          "host observations stale, missing, or from the future")
    _need(_integer(state.root_free_bytes, policy.min_root_bytes)
          and _integer(state.fleet_free_bytes, policy.min_fleet_bytes)
          and _integer(state.pool_free_bytes, policy.min_pool_bytes)
          and _integer(state.memory_available_bytes, policy.min_memory_bytes)
          and state.pool_mode == "rw"
          and _integer(state.pool_metadata_basis_points, 0) and state.pool_metadata_basis_points < 8000
          and state.storage_identity_sha256 == policy.storage_identity_sha256,
          "strict memory, mounted filesystem, or thin-pool guard failed")
    _need(all(type(n) is int and n == 0 for n in
              (state.active_guest_count, state.active_reservations, state.uncertain_custody_count))
          and state.manager_lock_free is True and state.custody_lock_free is True
          and state.successor_roots_absent is True, "host, custody, or additive stage is not inert")
    _need(type(state.observed_guard) is dict and _bytes(state.observed_guard) == _bytes(policy.scope.guard),
          "independently observed installed host guard differs")


def compile_review(
    policy, *, detached_policy_sha256, observed_source_bytes, observed_host, now_unix,
    run, workflow_blob, jobs, teardowns, spent_marker_bytes, github_observed_at_unix,
    require_full_run_green=False,
):
    """Returns private canonical bytes, with no filesystem, network, or subprocess call.

    Independently verify the detached pin, host observation provenance,
    source identities, exact GitHub attempt, and root-sealed readbacks before
    passing them here. A successful packet is not an activation format.
    """
    _need(type(policy) is AnchoredPolicy and _valid_sha(detached_policy_sha256)
          and detached_policy_sha256 == policy.exact_sha256, "detached reviewed policy pin differs")
    _need(type(observed_source_bytes) is dict and observed_source_bytes.keys() == set(_REQUIRED_ROLES),
          "candidate launcher/issuer or installed prerequisite bytes missing")
    for key, pin in policy.source_sha256:
        raw = observed_source_bytes[key]
        _need(type(raw) is bytes and bool(raw) and sha256(raw).hexdigest() == pin,
              "reviewed candidate or installed prerequisite bytes changed")
    _check_host(policy, observed_host, now_unix)
    _need(_integer(github_observed_at_unix, 1) and 0 <= now_unix - github_observed_at_unix <= 60,
          "exact-identity GitHub observations stale, missing or from the future")
    scope = policy.scope
    result = reviews.review(
        scope, run, workflow_blob, jobs, teardowns, spent_marker_bytes=spent_marker_bytes,
        observed_host_guard=observed_host.observed_guard, host_idle_verified=True,
    )
    _need(result["completed_serial_job_ids"] == (scope.cohort[0][0],)
          and result["remaining_serial_job_ids"] == tuple(x[0] for x in scope.cohort[1:]),
          "observation is not the exact post-canary starting point")
    _need(require_full_run_green is False, "deferred eligibility remains unresolved; run not green")
    private_run = {"repository": scope.repository, "run_id": scope.run_id, "attempt": scope.attempt,
                   "head_sha": scope.head_sha, "workflow_blob": scope.workflow_blob,
                   "image_sha256": scope.image_sha256}
    return _bytes({
        "schema_version": 1, "kind": "private-core-serial-preflight-no-authority",
        "requires_external_authorization": True, "live_eligible": False, "full_run_green": False,
        "deferred_job_unresolved": True, "generation": policy.generation,
        "detached_policy_sha256": detached_policy_sha256,
        "read_only_snapshot_unix": observed_host.observed_at_unix,
        "github_snapshot_unix": github_observed_at_unix,
        "scope": private_run,
        "next_review_job_id": result["next_review_job_id"],
        "remaining_serial_job_ids": result["remaining_serial_job_ids"],
        "deferred_job_id": result["excluded_deferred_job_id"],
    })
