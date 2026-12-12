"""Offline, read-only review model. Never authorizes publication, activation or a rerun."""
from dataclasses import dataclass
import re

HOST = "kali-strix1"
REPOSITORY = "newdarwindev/runspindle-core"
ROLES = {"worker", "policy", "receipt", "rollback"}
LIVE = {"queued", "in_progress"}
JOB_LIVE = LIVE | {"waiting", "pending", "requested"}

class Refused(ValueError):
    pass

def need(ok, reason):
    if not ok:
        raise Refused(reason)

def positive(value):
    return type(value) is int and value > 0

def pin(value, size):
    return type(value) is str and re.fullmatch(f"[0-9a-f]{{{size}}}", value) is not None

@dataclass(frozen=True)
class Identity:
    repository: str
    run_id: int
    attempt: int
    workflow_id: int
    head_sha: str
    workflow_sha256: str

@dataclass(frozen=True)
class Plan:
    prior: Identity
    host: str
    cohort: tuple  # (exact GitHub job name, exact normalized runner-label tuple)
    deferred: tuple  # exact names in cohort that can materialize after roots
    artifacts: tuple  # (role, sha256)
    approval_sha256: str

@dataclass(frozen=True)
class Observation:
    identity: Identity
    status: str
    conclusion: str | None

@dataclass(frozen=True)
class Job:
    identity: Identity
    job_id: int
    name: str
    labels: tuple
    status: str
    conclusion: str | None

@dataclass(frozen=True)
class Evidence:
    host: str
    prior: Observation
    latest: Observation
    next_state: str  # "verified_absent" only with authenticated latest + successor checks
    jobs: tuple
    prior_job_ids: tuple  # complete prior-attempt inventory, fetched independently
    jobs_complete: bool  # all pages, stable attempt identity bracketed across reads

@dataclass(frozen=True)
class Receipt:
    phase: str
    identity: Identity
    jobs: tuple
    authority: bool = False

def checked(callback, arg, reason):
    try:
        verified = callback(arg)
    except Exception:
        raise Refused(reason) from None
    need(verified is True, reason)

def preflight(phase, p, e, *, verify_approval, verify_artifact, verify_bundle):
    """Callbacks must independently verify the exact approval and role+digest pins.

    verify_bundle checks policy/receipt pairing and rollback against the installed
    predecessor. Observations are normalized fixture contracts, not GitHub wire JSON.
    Success is a review receipt only; there is no mutation path.
    """
    need(phase in {"before_dispatch", "after_materialization"}, "phase")
    a = p.prior
    need(a.repository == REPOSITORY and p.host == e.host == HOST, "host/repository")
    need(all(map(positive, (a.run_id, a.attempt, a.workflow_id)))
         and pin(a.head_sha, 40) and pin(a.workflow_sha256, 64), "scope")
    need(type(p.artifacts) is tuple and len(p.artifacts) == len(ROLES)
         and {role for role, _ in p.artifacts} == ROLES
         and all(pin(sha, 64) for _, sha in p.artifacts), "artifact pins")
    need(type(p.cohort) is tuple and 0 < len(p.cohort) <= 64, "cohort")
    wanted = {}
    for name, labels in p.cohort:
        need(type(name) is str and name.strip() == name and name and name not in wanted,
             "job name")
        need(type(labels) is tuple and labels and
             all(type(x) is str and x and x == x.strip().lower() for x in labels)
             and tuple(sorted(set(labels))) == labels, "job labels")
        wanted[name] = labels
    need(type(p.deferred) is tuple and all(type(name) is str and name in wanted for name in p.deferred)
         and len(set(p.deferred)) == len(p.deferred) < len(wanted), "deferred cohort")
    roots = wanted.keys() - set(p.deferred)
    need(pin(p.approval_sha256, 64), "approval")
    checked(verify_approval, p, "approval")
    for item in p.artifacts:
        checked(verify_artifact, item, "artifact " + item[0])
    checked(verify_bundle, p, "bundle/rollback relationship")
    need(e.prior == Observation(a, "completed", "cancelled"), "prior attempt drift")
    successor = Identity(a.repository, a.run_id, a.attempt + 1, a.workflow_id,
                         a.head_sha, a.workflow_sha256)
    need(type(e.prior_job_ids) is tuple and bool(e.prior_job_ids)
         and all(map(positive, e.prior_job_ids))
         and len(set(e.prior_job_ids)) == len(e.prior_job_ids), "prior job inventory")
    if phase == "before_dispatch":
        need(e.latest == e.prior and e.next_state == "verified_absent" and e.jobs == (),
             "successor not proven absent")
        return Receipt(phase, successor, ())
    need(e.next_state == "materialized" and e.latest.identity == successor
         and e.latest.status in LIVE and e.latest.conclusion is None, "live successor")
    need(e.jobs_complete is True and type(e.jobs) is tuple and len(roots) <= len(e.jobs) <= len(wanted),
         "job inventory incomplete")
    found = {}
    ids = set(e.prior_job_ids)
    for j in e.jobs:
        need(j.identity == successor and positive(j.job_id) and j.job_id not in ids,
             "job identity")
        need(j.name in wanted and j.name not in found and j.labels == wanted[j.name],
             "job labels/name")
        need((j.status in JOB_LIVE and j.conclusion is None)
             or (j.status == "completed" and j.conclusion == "success"), "job not eligible")
        found[j.name] = j.job_id
        ids.add(j.job_id)
    need(roots <= found.keys(), "root missing from observed jobs")
    return Receipt(phase, successor, tuple(sorted(found.items())))
