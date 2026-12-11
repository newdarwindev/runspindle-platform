"""Validate a finite post-canary review from independent observations. Never dispatch."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re


class ReviewRefused(ValueError):
    """Observed evidence is incomplete, failed, or outside the pinned scope."""


def _require(ok, message):
    if not ok:
        raise ReviewRefused(message)


def _positive_int(value):
    return type(value) is int and value > 0


def _hex(value, length):
    return type(value) is str and re.fullmatch(f"[a-f0-9]{{{length}}}", value) is not None


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _matches(row, expected, detail):
    _require(type(row) is dict and all(
        key in row and _canonical(row[key]) == _canonical(value)
        for key, value in expected.items()), detail)


@dataclass(frozen=True)
class ReviewScope:
    """Private, independently reviewed expectations, never inferred from observations."""

    repository: str
    repository_id: int
    run_id: int
    attempt: int
    head_sha: str
    head_branch: str
    workflow_id: int
    workflow_blob: str
    image_sha256: str
    # Baseline job, name and observed runner. This job was outside the serial cohort.
    baseline: tuple[int, str, int]
    # A separately excluded job with a consumed marker; not eligible in this review.
    deferred: tuple[int, str]
    # Original finite cohort in approved serial order, with the first job the canary.
    cohort: tuple[tuple[int, str], ...]
    canary_runner_id: int
    spent_marker_sha256: tuple[str, ...]
    guest_memory_limit_bytes: int
    guest_runtime_seconds: int

    def __post_init__(self):
        _require(_positive_int(self.repository_id) and _positive_int(self.run_id)
                 and _positive_int(self.attempt) and _positive_int(self.workflow_id)
                 and _positive_int(self.canary_runner_id), "invalid scope identity")
        _require(type(self.repository) is str and self.repository.count("/") == 1
                 and all(self.repository.split("/")) and type(self.head_branch) is str
                 and self.head_branch, "invalid scoped repository or branch")
        _require(_hex(self.head_sha, 40) and _hex(self.workflow_blob, 40)
                 and _hex(self.image_sha256, 64), "invalid scope digests")
        _require(type(self.baseline) is tuple and len(self.baseline) == 3
                 and _positive_int(self.baseline[2]) and self.baseline[2] != self.canary_runner_id
                 and type(self.deferred) is tuple and len(self.deferred) == 2
                 and type(self.cohort) is tuple and self.cohort, "invalid cohort scope")
        jobs = (self.baseline[:2], self.deferred, *self.cohort)
        _require(all(type(job) is tuple and len(job) == 2 and _positive_int(job[0])
                     and type(job[1]) is str and job[1] for job in jobs), "invalid scoped job")
        _require(len({job[0] for job in jobs}) == len(jobs), "overlapping job scope")
        _require(type(self.spent_marker_sha256) is tuple and self.spent_marker_sha256
                 and all(_hex(pin, 64) for pin in self.spent_marker_sha256)
                 and len(set(self.spent_marker_sha256)) == len(self.spent_marker_sha256),
                 "invalid spent marker pins")
        _require(_positive_int(self.guest_memory_limit_bytes)
                 and _positive_int(self.guest_runtime_seconds), "invalid bounds")

    @property
    def guard(self):
        return {
            "max_parallel": 1, "memory_limit_bytes": self.guest_memory_limit_bytes,
            "runtime_max_seconds": self.guest_runtime_seconds,
        }


@dataclass(frozen=True)
class TeardownEvidence:
    """Existing ledger and independent readback of one root-sealed archive."""

    resource: dict
    sealed_archive: dict


def _matches_teardown(scope, row, evidence):
    _require(type(evidence) is TeardownEvidence, "independent teardown readback missing")
    job_id, runner_id, runner_name = row["id"], row.get("runner_id"), row.get("runner_name")
    _require(_positive_int(runner_id) and type(runner_name) is str and runner_name,
             "positive GitHub assigned runner required")
    if job_id == scope.cohort[0][0]:
        _require(runner_id == scope.canary_runner_id, "canary runner differs")
    resource = evidence.resource
    _matches(resource, {"requested_job": job_id, "phase": "destroyed",
                       "repository": scope.repository.split("/")[1], "runner_name": runner_name},
             "destroyed ledger resource does not match assigned job")
    identity = resource.get("id")
    _require(_hex(identity, 32), "invalid ledger resource identity")
    details = resource.get("details")
    _matches(details, {
        "run_id": scope.run_id, "workflow_id": scope.workflow_id, "runner_id": runner_id,
        "memory_limit_bytes": scope.guest_memory_limit_bytes, "image_sha256": scope.image_sha256,
        "retention_custody_verified": True, "guest_payload_disposal_complete": True,
        "image_retained_dependencies_v1": [],
    }, "missing exact runner, image, bounds, or custody")
    result = details.get("pilot_result")
    _matches(result, {
        "resource": identity, "job_name": row["name"], "workflow_blob": scope.workflow_blob,
        "cleanup": "verified", "cleanup_errors": [],
    }, "terminal ledger report differs")
    _require("error" not in result, "terminal ledger reports an error")
    _matches(result.get("job"), {
        "id": job_id, "run_id": scope.run_id, "head_sha": scope.head_sha, "runner_id": runner_id,
        "runner_name": runner_name, "conclusion": "success",
    }, "GitHub terminal and ledger observations disagree")
    _matches(result.get("cleanup_outcome"), {
        "schema_version": 2, "status": "verified", "logs_and_evidence": "preserved",
        "steps": {key: "verified" for key in (
            "guest_stop", "guest_payload_disposal", "runner_registration_removal"
        )},
    }, "teardown incomplete")
    disposal = details.get("guest_payload_disposal")
    _require(type(disposal) is dict and type(disposal.get("files")) is dict, "custody intent missing")
    inode = disposal["files"].get("serial.log")
    checksum = disposal.get("serial_sha256")
    _require(type(inode) is list and len(inode) == 3 and all(_positive_int(n) for n in inode)
             and _hex(checksum, 64), "non-empty sealed serial evidence missing")
    _matches(evidence.sealed_archive, {
        "resource": identity, "serial": {"identity": inode, "sha256": checksum},
    }, "independent root archive readback differs")
    return runner_id, identity


def review(scope, run, workflow_blob, jobs, teardowns, *, spent_marker_bytes,
           observed_host_guard, host_idle_verified):
    """Return an inert review, not approval. Verify input provenance externally."""
    _require(type(scope) is ReviewScope, "reviewed scope required")
    _matches(run, {"id": scope.run_id, "workflow_id": scope.workflow_id,
                   "run_attempt": scope.attempt, "head_sha": scope.head_sha,
                   "head_branch": scope.head_branch, "event": "push"}, "run identity drift")
    repos = {"id": scope.repository_id, "full_name": scope.repository}
    _matches(run.get("repository"), repos, "repository drift")
    _matches(run.get("head_repository"), repos, "head repository drift")
    _require(workflow_blob == scope.workflow_blob and _canonical(observed_host_guard)
             == _canonical(scope.guard) and host_idle_verified is True,
             "workflow or guard drift, or host not independently verified idle")
    _require(type(spent_marker_bytes) is tuple and all(type(raw) is bytes for raw in spent_marker_bytes)
             and tuple(sha256(raw).hexdigest() for raw in spent_marker_bytes)
             == scope.spent_marker_sha256, "historical spent evidence drift")
    baseline_id, baseline_name, baseline_runner = scope.baseline
    deferred_id = scope.deferred[0]
    expected = dict((*scope.cohort, scope.deferred, (baseline_id, baseline_name)))
    observed = {}
    for row in jobs:
        _require(type(row) is dict, "malformed attempt job")
        job_id = row.get("id")
        _require(_positive_int(job_id) and job_id in expected and job_id not in observed,
                 "unexpected or duplicate attempt job")
        _matches(row, {"name": expected[job_id], "run_id": scope.run_id,
                       "run_attempt": scope.attempt, "head_sha": scope.head_sha}, "job identity drift")
        observed[job_id] = row
    _require(observed.keys() == expected.keys(), "exact attempt inventory is incomplete")
    _matches(observed[baseline_id], {
        "status": "completed", "conclusion": "success", "runner_id": baseline_runner,
    }, "baseline component changed")
    _require(observed[deferred_id].get("status") == "queued", "deferred job is not untouched")
    ordered = [item[0] for item in scope.cohort]
    done = []
    for job_id in (deferred_id, *ordered):
        row = observed[job_id]
        if row.get("status") == "queued":
            rid = row.get("runner_id")
            _require((rid is None or (type(rid) is int and rid == 0))
                     and row.get("runner_name") in (None, "") and row.get("conclusion") is None,
                     "queued job is assigned or terminal")
        else:
            _require(row.get("status") == "completed" and row.get("conclusion") == "success",
                     "serial job running, failed, or uncertain: stop")
            done.append(job_id)
    _require(done and done == ordered[:len(done)], "completed jobs must form a nonempty serial prefix")
    _require(type(teardowns) is dict and teardowns.keys() == set(done), "one teardown per success required")
    proofs = [_matches_teardown(scope, observed[job_id], teardowns[job_id]) for job_id in done]
    _require(len({baseline_runner, *(runner for runner, _ in proofs)}) == len(proofs) + 1
             and len({identity for _, identity in proofs}) == len(proofs), "runner or resource reused")
    remaining = tuple(ordered[len(done):])
    return {
        "schema_version": 1, "kind": "inert-post-canary-review-no-authority",
        "completed_serial_job_ids": tuple(done), "remaining_serial_job_ids": remaining,
        "excluded_deferred_job_id": deferred_id,
        "next_review_job_id": remaining[0] if remaining else None,
    }
