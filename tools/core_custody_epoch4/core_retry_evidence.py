"""Read-only evidence binding for a fresh, full ordinary Core retry.

This is not an approval, claim, selector, or production integration. The
versioned worker and reservation entry points must supply independently
verified root-scoped activation/custody digests and trusted GitHub GET results.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

ROOTS = ("quality", "component", "rust", "mutation_1", "mutation_3", "mutation_4",
         "auth_1", "auth_2", "auth_3", "auth_4", "auth_5")
AUTH = frozenset(k for k in ROOTS if k.startswith("auth_"))
PARTITIONS = frozenset(("quality", "component", "rust", "mutation_1", "mutation_2",
                         "mutation_3", "mutation_4"))
NAMES = frozenset(ROOTS) | {"mutation_2", "strix-linux-x64"}
DEPENDENCIES = {"mutation_2": AUTH, "strix-linux-x64": PARTITIONS}


class EvidenceRejected(ValueError):
    pass


def need(condition, reason):
    if not condition:
        raise EvidenceRejected(reason)


def positive(value):
    return type(value) is int and value > 0


def digest(value, count=64):
    return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{count}}}", value) is not None


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


@dataclass(frozen=True)
class VerifiedScope:
    repository_id: int
    private: bool
    actor_id: int
    run_id: int
    attempt: int
    workflow_id: int
    branch: str
    head: str
    workflow_blob: str
    partition_blob: str
    image: str
    original_receipt: str
    candidate_policy: str
    active_selector: str
    prior_job_ids: tuple[int, ...]
    expires_unix: int

    def verify_shape(self, now_unix):
        need(all(map(positive, (self.repository_id, self.actor_id, self.run_id,
                               self.attempt, self.workflow_id, self.expires_unix, now_unix)))
             and self.attempt >= 2 and now_unix < self.expires_unix
             and type(self.private) is bool and isinstance(self.branch, str)
             and re.fullmatch(r"ci/[a-zA-Z0-9._-]+", self.branch)
             and all(digest(x, 40) for x in (self.head, self.workflow_blob, self.partition_blob))
             and all(digest(x) for x in (self.image, self.original_receipt, self.candidate_policy,
                                         self.active_selector))
             and type(self.prior_job_ids) is tuple and len(self.prior_job_ids) == len(NAMES)
             and all(map(positive, self.prior_job_ids))
             and tuple(sorted(set(self.prior_job_ids))) == self.prior_job_ids,
             "incomplete, expired or malformed approved scope")


@dataclass(frozen=True)
class Evidence:
    job_id: int
    logical_name: str
    snapshot_sha256: str


def _fresh_binding(scope, *, now_unix, run, workflow_blob, partition_blob, job_rows,
                   complete_page, disposed_jobs, chosen_job_id, custody):
    need(type(scope) is VerifiedScope, "caller must supply independently verified scope")
    scope.verify_shape(now_unix)
    expected = {"id": scope.run_id, "run_attempt": scope.attempt, "workflow_id": scope.workflow_id,
                "path": ".github/workflows/validation.yml", "event": "push", "head_branch": scope.branch,
                "head_sha": scope.head}
    need(type(run) is dict and all(canonical(run.get(k)) == canonical(v) for k, v in expected.items())
         and run.get("status") in ("queued", "in_progress") and run.get("conclusion") is None
         and workflow_blob == scope.workflow_blob and partition_blob == scope.partition_blob,
         "fresh run, workflow or partition identity differs")
    for k in ("repository", "head_repository"):
        repo = run.get(k)
        need(type(repo) is dict and type(repo.get("id")) is int and repo.get("id") == scope.repository_id
             and repo.get("private") is scope.private
             and repo.get("full_name") == "newdarwindev/runspindle-core", "wrong source repository")
    for k in ("actor", "triggering_actor"):
        who = run.get(k)
        need(type(who) is dict and type(who.get("id")) is int and who.get("id") == scope.actor_id,
             "unapproved run actor")
    need(type(custody) is dict and custody == {"image": scope.image, "original_receipt": scope.original_receipt,
           "candidate_policy": scope.candidate_policy, "active_selector": scope.active_selector},
         "custody snapshot differs")
    need(complete_page is True and type(job_rows) in (tuple, list)
         and len(ROOTS) <= len(job_rows) <= len(NAMES)
         and type(disposed_jobs) is dict and all(positive(k) and digest(v) for k, v in disposed_jobs.items())
         and positive(chosen_job_id), "incomplete exact attempt observer")
    jobs, ids, succeeded = {}, set(), set()
    for row in job_rows:
        need(type(row) is dict, "invalid job row")
        name = row.get("name")
        need(isinstance(name, str) and name.startswith("validation / "), "not an exact Core job")
        k = name.removeprefix("validation / ")
        job_id = row.get("id")
        need(k in NAMES and k not in jobs and positive(job_id)
             and job_id not in ids and job_id not in scope.prior_job_ids,
             "unexpected, duplicate or attempt-1 job")
        need(type(row.get("run_id")) is int and row["run_id"] == scope.run_id
             and type(row.get("run_attempt")) is int and row["run_attempt"] == scope.attempt
             and row.get("head_sha") == scope.head
             and row.get("labels") == [f"runspindle-strix-direct-{scope.run_id}-{scope.attempt}-{k}"],
             "stale or drifted job label/attempt")
        status, result, runner = row.get("status"), row.get("conclusion"), row.get("runner_id")
        if status == "completed":
            need(result == "success" and positive(runner) and job_id in disposed_jobs,
                 "terminal failure or the independent teardown receipt is missing")
            succeeded.add(k)
        else:
            need(status in ("queued", "pending", "waiting") and result is None
                 and (runner is None or type(runner) is int and runner == 0) and not row.get("runner_name"),
                 "busy or ambiguous ordinary attempt")
        jobs[k] = (job_id, status, result, runner, disposed_jobs.get(job_id))
        ids.add(job_id)
    need(set(ROOTS) <= jobs.keys() and set(disposed_jobs) == {jobs[k][0] for k in succeeded},
         "incomplete fresh root jobs or foreign teardown proof")
    for k, deps in DEPENDENCIES.items():
        if k in jobs and jobs[k][1] in ("queued", "completed"):
            need(deps <= succeeded, "dependency not proved by this attempt")
    matches = [k for k, (job_id, status, _, _, _) in jobs.items()
               if job_id == chosen_job_id and status == "queued"]
    need(len(matches) == 1, "selected job is not freshly queued")
    locked_inputs = {"scope": vars(scope), "custody": custody, "jobs": jobs, "chosen": matches[0]}
    return Evidence(chosen_job_id, matches[0], sha256(canonical(locked_inputs)).hexdigest())


def worker_evidence(scope, **independent_snapshot):
    return _fresh_binding(scope, **independent_snapshot)


def require_reservation_evidence(scope, worker_proof, **independent_snapshot):
    """Re-evaluate with independently reread inputs under the reservation gate."""
    need(type(worker_proof) is Evidence, "no typed worker proof")
    evidence = _fresh_binding(scope, **independent_snapshot)
    need(evidence == worker_proof, "worker and reservation views differ")
    return evidence
