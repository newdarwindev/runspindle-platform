"""Inactive Core serial admission. No verifier, signer, selector or launcher defaults."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
import json

from tools.runner_fleet.backend import VerifiedImageReceipt
from .core_retry_evidence import (
    DEPENDENCIES, NAMES, VerifiedScope, canonical, digest, need, positive, worker_evidence,
)
from .core_retry_native_v1 import NativeEvidence
from .core_retry_observer_v1 import (
    CORE, PARTITIONS, RUN_FIELDS, WORKFLOW, _blob, _fields, _roster,
)

BASE = "cf34b93df9740d49c31d2d1fc8d92002e59ceb01"
REQUEST = "strix-ordinary-unblock-20261212T0452Z"
HOST = "kali-strix1"
SHORT = "runspindle-core"
# Attempt 1 inventory from tools/serial_review/replay.py. Never eligible.
PRIOR = dict(quality=149039842011, component=149039841502, rust=149039842276,
             mutation_1=149039842016, mutation_3=149039842049, mutation_4=149039842000,
             auth_1=149039842055, auth_2=149039841933, auth_3=149039842096,
             auth_4=149039842249, auth_5=149039842208, mutation_2=149875825984,
             **{"strix-linux-x64": 149875822611})
PRIOR_RESULTS = {"component": "success", "mutation_4": "success",
                 "mutation_2": "skipped", "strix-linux-x64": "failure"}
FIXED = dict(repository_id=1456479093, private=False, actor_id=329000935,
             run_id=48514187992, attempt=2, workflow_id=417698608,
             branch="ci/core-a5-shared-lock-qualification-20261210",
             head="8fd353625fb7724ae0aadd4b6ff16a36b4b3c898",
             workflow_blob="744358f5cf2653f7bb39d38323b9331271967e7d",
             partition_blob="5adb7a992f9d10dbc836f5af6c15e6db4a40173c",
             image="a5db32338fd6721c53e5b5078d82220c4186181a25da28b6aee726787f632cd0",
             prior_job_ids=tuple(sorted(PRIOR.values())))
GRAPH = {name: sorted(DEPENDENCIES.get(name, ())) for name in sorted(NAMES)}
HEADER = dict(kind="ordinary-core-serial-v2", version=2, host=HOST, repository=CORE,
              audience="strix-ordinary-serial", request=REQUEST, platform=BASE,
              graph=GRAPH, workflow=WORKFLOW, partitions=PARTITIONS, event="push",
              memory_limit_bytes=7 << 30, serial_slots=1)
STEM = "ordinary-core-retry-v2"
ATTEMPT = f"{STEM}:1456479093:48514187992:2"


def _ledger(state):
    return [dict(r) | {"details": json.loads(r["details"])}
            for r in state.db.execute("SELECT * FROM resources ORDER BY created")]


@dataclass(frozen=True)
class Source:
    """Trusted protected callbacks, separately provisioned for each read."""
    read_grant: object
    verify_signature: object
    read_release: object
    get: object
    custody: object
    sealed_archive: object
    runner_absent: object
    locally_ready: object
    now: object

    def scope(self, grant, release, start):
        raw = self.read_grant()
        need(type(raw) is bytes and 0 < len(raw) <= 16384 and digest(grant)
             and sha256(raw).hexdigest() == grant and self.verify_signature(raw) is True,
             "missing or unauthenticated V2 grant")
        need(digest(release) and self.read_release(HOST) == release,
             "release readback differs")
        doc = json.loads(raw)
        need(type(doc) is dict and type(doc.get("scope")) is dict, "invalid V2 document")
        data = doc["scope"]
        extra = {"original_receipt", "active_selector", "candidate_policy", "expires_unix"}
        need(data.keys() == FIXED.keys() | extra and
             raw == canonical(HEADER | {"release_sha256": release,
                                        "scope": data | FIXED}), "wrong V2 scope")
        scope = VerifiedScope(**(data | FIXED))
        scope.verify_shape(start)
        return scope

    def observe(self, state, grant, release, job=None, *, successor_absent=None):
        start = self.now()
        scope = self.scope(grant, release, start)
        prior = job is None
        number = scope.attempt - 1 if prior else scope.attempt
        path = f"/repos/{CORE}/actions/runs/{scope.run_id}"
        attempt = f"{path}/attempts/{number}"

        def current():
            row = _fields(self.get("GET", path), RUN_FIELDS)
            need(canonical(row) == canonical(_fields(self.get("GET", attempt), RUN_FIELDS)),
                 "not current attempt")
            return row

        run = current()
        _blob(self.get, WORKFLOW, scope.head, scope.workflow_blob)
        _blob(self.get, PARTITIONS, scope.head, scope.partition_blob)
        rows = _roster(self.get, attempt + "/jobs", scope)
        native = NativeEvidence(_ledger, self.sealed_archive, self.runner_absent, self.custody,
                                lambda *_: HEADER["memory_limit_bytes"])
        custody = native.custody(state, scope)
        if prior:
            _predecessor(scope, run, rows)
            need(callable(successor_absent) and successor_absent(path + "/attempts/2") is True,
                 "successor absence not verified")
        else:
            disposed = {r["id"]: native.teardown(state, scope, r)
                        for r in rows if r["status"] == "completed"}
        need(canonical(rows) == canonical(_roster(self.get, attempt + "/jobs", scope))
             and canonical(run) == canonical(current()), "unstable attempt")
        end = self.now()
        scope.verify_shape(end)
        need(0 <= end - start <= 30, "stale readback")
        if prior:
            return {"authority": False, "attempt": number + 1, "grant_sha256": grant}
        proof = worker_evidence(scope, now_unix=end, run=run, workflow_blob=scope.workflow_blob,
                                partition_blob=scope.partition_blob, job_rows=rows,
                                complete_page=True, disposed_jobs=disposed,
                                chosen_job_id=job["id"], custody=custody)
        chosen = next(r for r in rows if r["id"] == proof.job_id)
        need(select(rows, self.locally_ready) == chosen, "wrong ready job")
        finished = self.now()
        scope.verify_shape(finished)
        need(end <= finished <= start + 30, "eligibility readback expired")
        need(job.get("repository") in (SHORT, CORE) and positive(job["id"])
             and all(canonical(job.get(k, x)) == canonical(x) for k, x in
                     (("workflow_id", scope.workflow_id), ("repository_id", scope.repository_id),
                      ("actor_id", scope.actor_id)))
             and canonical(_fields(job, chosen.keys())) == canonical(chosen)
             and job.get("event", "push") == "push", "worker job drift")
        roster = tuple((r["name"].removeprefix("validation / "), r["id"],
                        disposed.get(r["id"])) for r in rows)
        return Preview(grant, release, proof.logical_name, proof.job_id, roster,
                       sha256(canonical([run, rows, proof.snapshot_sha256])).hexdigest(), end)


def _predecessor(scope, run, rows):
    expected = dict(id=scope.run_id, run_attempt=1, workflow_id=scope.workflow_id,
                    head_sha=scope.head, head_branch=scope.branch, event="push",
                    path=WORKFLOW, status="completed", conclusion="cancelled")
    repo = dict(id=scope.repository_id, full_name=CORE, private=False)
    need(canonical(_fields(run, expected)) == canonical(expected)
         and all(canonical(_fields(run[k], repo)) == canonical(repo)
                 for k in ("repository", "head_repository"))
         and all(canonical(run[k]["id"]) == canonical(scope.actor_id)
                 for k in ("actor", "triggering_actor"))
         and len(rows) == len(PRIOR), "wrong predecessor")
    for row in rows:
        name = row["name"].removeprefix("validation / ")
        expected = dict(id=PRIOR.get(name), name="validation / " + name, run_attempt=1,
                        run_id=scope.run_id, head_sha=scope.head, status="completed",
                        conclusion=PRIOR_RESULTS.get(name, "cancelled"),
                        labels=[f"runspindle-strix-direct-{scope.run_id}-1-{name}"])
        need(canonical(_fields(row, expected)) == canonical(expected), "wrong prior job")


@dataclass(frozen=True)
class Preview:
    grant: str
    release: str
    name: str
    job_id: int
    roster: tuple
    snapshot: str
    observed: int


def select(rows, locally_ready):
    """One bounded scan after roster validation. Only explicit local blocks skip."""
    queued = sorted((r for r in rows if r["status"] == "queued"), key=lambda r: r["id"])
    need(len(rows) <= len(NAMES) and len({r["id"] for r in queued}) == len(queued),
         "invalid scan")
    for row in queued:
        ready = locally_ready(json.loads(canonical(row)))
        need(type(ready) is bool, "uncertain eligibility")
        if ready:
            return row
    return None


@dataclass(frozen=True)
class Registration:
    worker: Source
    reservation: Source
    receipt: VerifiedImageReceipt
    grant: str
    release: str

    def _check(self, state, details):
        need(type(self.worker) is Source and type(self.reservation) is Source
             and all(callable(fn) for src in (self.worker, self.reservation)
                     for fn in vars(src).values())
             and all(getattr(self.worker, k) != getattr(self.reservation, k)
                     for k in ("read_grant", "read_release", "get", "custody", "sealed_archive",
                               "runner_absent", "locally_ready")),
             "independent protected sources required")
        need(type(self.receipt) is VerifiedImageReceipt and self.receipt.test_only is False
             and self.receipt.sha256 == FIXED["image"]
             and getattr(state, "ordinary_custody_transition", None) is None
             and type(details) is dict and details.get("direct_batch") is None
             and details.get("image_path") == str(self.receipt.path)
             and details.get("image_sha256") == self.receipt.sha256
             and all(positive(details.get(k)) for k in ("run_id", "workflow_id", "memory_limit_bytes"))
             and details.get("run_id") == FIXED["run_id"]
             and details.get("workflow_id") == FIXED["workflow_id"]
             and details.get("memory_limit_bytes") == HEADER["memory_limit_bytes"],
             "wrong serial route or image")
        self.receipt.check_identity()
        need(not state.active(), "unsettled resource")

    @contextmanager
    def guard(self, state):
        backend = getattr(state, "image_maintenance", None)
        need(getattr(backend, "test_only", None) is False
             and getattr(state, "image_maintenance_mode", None) == "shared"
             and not state.db.in_transaction, "shared custody required before manager")
        with backend.locked(exclusive=False, participant="state"), state.lock():
            yield

    def preflight(self, state, details, successor_absent):
        with self.guard(state):
            self._check(state, details)
            need(state.get(ATTEMPT) is None and state.get(f"{STEM}:grant:{self.grant}") is None
                 and state.get("ordinary-core-retry-v1:attempt:1456479093:48514187992:2") is None,
                 "attempt already consumed")
            return self.worker.observe(state, self.grant, self.release,
                                       successor_absent=successor_absent)

    def reserve(self, state, job, details):
        with self.guard(state):
            self._check(state, details)
            proof = self.worker.observe(state, self.grant, self.release, job)
        return state.reserve(job | {"repository": SHORT}, details=details,
                             retry_v2=self, preview_v2=proof)

    def claim(self, state, job, details, proof):
        need(state.db.in_transaction and job.get("repository") == SHORT, "wrong transaction")
        self._check(state, details)
        fresh = self.reservation.observe(state, self.grant, self.release, job)
        need(0 <= fresh.observed - proof.observed <= 30 and
             proof == replace(fresh, observed=proof.observed),
             "worker and State disagree")
        record = _claim(state, fresh)
        self.receipt.check_identity()
        # Recheck lifetime and release after the database work, still before allocation.
        scope = self.reservation.scope(self.grant, self.release, fresh.observed)
        end = self.reservation.now()
        scope.verify_shape(end)
        need(0 <= end - proof.observed <= 30, "preview expired before allocation")
        return record


def _claim(state, proof):
    """Persist the entire observed mapping before allocating this one resource."""
    binding = {"grant": proof.grant, "release": proof.release}
    grant_key = f"{STEM}:grant:{proof.grant}"
    need(state.get("ordinary-core-retry-v1:attempt:1456479093:48514187992:2") is None,
         "attempt claimed by V1")
    old = state.get(ATTEMPT)
    need(old == state.get(grant_key) and old in (None, binding), "attempt already bound")

    def insert(key, value):
        state.db.execute("INSERT INTO control VALUES (?,?)", (key, canonical(value).decode()))

    if old is None:
        insert(ATTEMPT, binding)
        insert(grant_key, binding)
    roster = {name: (job_id, receipt) for name, job_id, receipt in proof.roster}
    resources = {}
    for resource in _ledger(state):
        if resource["repository"] in (CORE, SHORT):
            resources.setdefault(resource["requested_job"], []).append(resource)
    for name in GRAPH:
        key = f"{ATTEMPT}:name:{name}"
        previous = state.get(key)
        if name not in roster:
            need(previous is None, "job disappeared")
            continue
        job_id, receipt = roster[name]
        reverse = f"{STEM}:1456479093:job:{job_id}"
        if previous is None:
            need(state.get(reverse) is None, "recycled job ID")
            insert(key, job_id)
            insert(reverse, name)
        else:
            need(previous == job_id and state.get(reverse) == name, "job remapped")
        claim = state.get(f"{ATTEMPT}:claim:{name}")
        need((claim is None) == (receipt is None), "unclaimed success or uncertain teardown")
        matches = resources.get(job_id, [])
        need(state.get(f"ordinary-core-retry-v1:job:1456479093:{job_id}") is None,
             "ID claimed by V1")
        if claim is None:
            need(not matches, "job already in fleet history")
        else:
            need(len(matches) == 1 and matches[0]["phase"] == "destroyed"
                 and matches[0]["details"].get("ordinary_core_retry_v2") == claim
                 and claim["logical_name"] == name and claim["release"] == proof.release
                 and claim["job_id"] == job_id and claim["grant"] == proof.grant, "claim drift")
            teardown = f"{ATTEMPT}:teardown:{name}"
            if state.get(teardown) is None:
                insert(teardown, receipt)
            need(state.get(teardown) == receipt, "teardown changed")
    record = binding | dict(job_id=proof.job_id, logical_name=proof.name,
                            evidence_sha256=proof.snapshot)
    insert(f"{ATTEMPT}:claim:{proof.name}", record)
    return record
