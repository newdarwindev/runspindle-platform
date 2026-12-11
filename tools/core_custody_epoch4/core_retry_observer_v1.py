"""Exact-attempt REST observer for the closed ordinary Core retry route."""
import base64
import binascii
from dataclasses import dataclass, fields
from hashlib import sha1, sha256
import json

from .core_retry_evidence import (
    NAMES, VerifiedScope, canonical, digest, need, positive, worker_evidence,
)
from .core_retry_gate_v1 import AuthenticatedRead

CORE = "newdarwindev/runspindle-core"
WORKFLOW = ".github/workflows/validation.yml"
PARTITIONS = "validation-partitions.json"
GRANT_KIND = "ordinary-core-retry-signed-scope-v1"
GRANT_AUDIENCE = "runspindle-strix-ordinary-core-retry-v1"
GRANT_HOST = "strix"
# A short signed expiry must not admit a job that cannot finish inside the
# existing bounded ordinary-job envelope. This is a source-side floor only;
# it does not qualify that envelope or imply operator approval.
MIN_EXECUTION_LIFETIME_SECONDS = 900
RUN_FIELDS = (
    "id", "run_attempt", "workflow_id", "event", "path", "head_branch", "head_sha",
    "status", "conclusion", "updated_at", "actor", "triggering_actor", "repository",
    "head_repository",
)
JOB_FIELDS = (
    "id", "run_id", "run_attempt", "head_branch", "head_sha", "labels", "name",
    "status", "conclusion", "runner_id", "runner_name", "started_at", "completed_at",
)


def _document(raw, detached_digest, verify_signature):
    # The detached digest must be provisioned independently by the reviewed wrapper.
    # The authenticator must verify a signature for this new kind; E4 pins cannot be
    # treated as authorization for a broader route.
    need(type(raw) is bytes and 0 < len(raw) <= 16384 and digest(detached_digest)
         and sha256(raw).hexdigest() == detached_digest
         and callable(verify_signature) and verify_signature(raw) is True,
         "signed exact retry scope missing or not authentic")
    try:
        doc = json.loads(raw)
        keys = {field.name for field in fields(VerifiedScope)}
        need(type(doc) is dict and set(doc) == {"kind", "version", "audience", "host", "scope"}
             and doc["kind"] == GRANT_KIND and type(doc["version"]) is int
             and doc["version"] == 1 and doc["audience"] == GRANT_AUDIENCE
             and doc["host"] == GRANT_HOST and canonical(doc) == raw
             and type(doc["scope"]) is dict and set(doc["scope"]) == keys
             and type(doc["scope"]["prior_job_ids"]) is list,
             "unrecognized signed retry scope")
        data = doc["scope"] | {"prior_job_ids": tuple(doc["scope"]["prior_job_ids"])}
        return VerifiedScope(**data)
    except (TypeError, UnicodeError, ValueError) as error:
        from .core_retry_evidence import EvidenceRejected
        raise EvidenceRejected("malformed signed retry scope") from error


def _fields(row, keys):
    need(type(row) is dict and set(keys) <= row.keys(), "incomplete GitHub observation")
    return {key: row[key] for key in keys}


def _blob(get, name, head, expected):
    row = get("GET", f"/repos/{CORE}/contents/{name}?ref={head}")
    _fields(row, ("path", "sha", "type", "encoding", "size", "content"))
    size = row["size"]
    need(type(size) is int and 0 < size <= 262144 and row["path"] == name
         and row["sha"] == expected and row["type"] == "file"
         and row["encoding"] == "base64" and type(row["content"]) is str
         and len(row["content"]) < 400000,
         "exact committed source blob not returned")
    try:
        encoded = "".join(row["content"].splitlines()).encode("ascii")
        body = base64.b64decode(encoded, validate=True)
    except (binascii.Error, UnicodeError) as error:
        from .core_retry_evidence import EvidenceRejected
        raise EvidenceRejected("malformed committed source body") from error
    header = f"blob {len(body)}\x00".encode()
    # Git SHA-1 object identity, not a signature or trust primitive.
    need(len(body) == size and sha1(header + body, usedforsecurity=False).hexdigest() == expected,
         "source bytes differ from commit pin")
    return expected


def _roster(get, path, scope):
    first = _fields(get("GET", path + "?per_page=100&page=1"), ("total_count", "jobs"))
    end = _fields(get("GET", path + "?per_page=100&page=2"), ("total_count", "jobs"))
    count = first["total_count"]
    need(type(count) is int and 0 < count <= len(NAMES)
         and type(first["jobs"]) is list and len(first["jobs"]) == count
         and type(end["total_count"]) is int and end["total_count"] == count
         and type(end["jobs"]) is list and end["jobs"] == [],
         "GitHub pages do not prove a complete bounded attempt")
    rows = []
    for row in first["jobs"]:
        job = _fields(row, JOB_FIELDS)
        need(job["head_branch"] == scope.branch and positive(job["id"]),
             "job readback branch or ID drift")
        rows.append(job)
    need(len({row["id"] for row in rows}) == count, "duplicate GitHub job IDs")
    return sorted(rows, key=lambda row: row["id"])


@dataclass(frozen=True)
class RetryObserver:
    # These providers are supplied only by a future reviewed protected wrapper.
    read_authority: object
    verify_signature: object
    detached_digest: str
    read_github: object
    read_custody: object
    read_teardown: object
    now: object

    def __call__(self, state, job):
        need(all(map(callable, (self.read_authority, self.verify_signature, self.read_github,
                               self.read_custody, self.read_teardown, self.now))),
             "protected readback sources are not wired")
        start = self.now()
        scope = _document(self.read_authority(), self.detached_digest, self.verify_signature)
        scope.verify_shape(start)
        need(scope.expires_unix - start >= MIN_EXECUTION_LIFETIME_SECONDS,
             "signed scope has too little remaining execution lifetime")
        need(type(job) is dict and job.get("repository") == CORE and positive(job.get("id")),
             "no exact Core dispatch job")
        if "retry_dispatch_v1" in job:
            need(canonical(job["retry_dispatch_v1"]) == canonical({
                "run_id": scope.run_id, "head": scope.head, "branch": scope.branch,
                "workflow_id": scope.workflow_id, "image": scope.image,
            }), "dispatcher and signed source bindings differ")
        get = self.read_github
        path = f"/repos/{CORE}/actions/runs/{scope.run_id}"
        attempt = f"{path}/attempts/{scope.attempt}"
        current = _fields(get("GET", path), RUN_FIELDS)
        run = _fields(get("GET", attempt), RUN_FIELDS)
        need(current == run, "pinned attempt is not the current GitHub attempt")
        workflow = _blob(get, WORKFLOW, scope.head, scope.workflow_blob)
        partitions = _blob(get, PARTITIONS, scope.head, scope.partition_blob)
        rows = _roster(get, attempt + "/jobs", scope)
        custody = self.read_custody(state, scope)
        disposed = {row["id"]: self.read_teardown(state, scope, row)
                    for row in rows if row["status"] == "completed"}
        need(_roster(get, attempt + "/jobs", scope) == rows
             and _fields(get("GET", path), RUN_FIELDS) == current
             and _fields(get("GET", attempt), RUN_FIELDS) == run,
             "GitHub attempt or job roster changed while observed")
        now = self.now()
        need(positive(now) and 0 <= now - start <= 30, "readback freshness expired")
        facts = {"now_unix": now, "run": run, "workflow_blob": workflow,
                 "partition_blob": partitions, "job_rows": rows, "complete_page": True,
                 "disposed_jobs": disposed, "chosen_job_id": job["id"], "custody": custody}
        worker_evidence(scope, **facts)  # reject before returning typed inputs
        return AuthenticatedRead(self.detached_digest, scope, facts)
