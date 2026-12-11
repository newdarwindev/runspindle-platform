"""Read-only native callback adapter for a separately reviewed closure.

The production wrapper must pin and supply the existing native readers. A V1
receipt or bare True is not proof that a new policy/selector was qualified.
"""
from dataclasses import dataclass
from hashlib import sha256

from .core_retry_evidence import canonical, digest, need, positive
from .core_retry_observer_v1 import CORE


def _matches(row, expected):
    return type(row) is dict and all(canonical(row.get(k)) == canonical(v) for k, v in expected.items())


@dataclass(frozen=True)
class NativeEvidence:
    ledger: object
    sealed_archive: object
    runner_absent: object
    storage_and_custody: object
    memory_limit: object

    def custody(self, state, scope):
        need(callable(self.ledger) and callable(self.storage_and_custody), "native custody reader missing")
        resources = self.ledger(state)
        need(type(resources) is list and all(_matches(r, {"phase": "destroyed"}) for r in resources),
             "native ledger contains an unsettled resource")
        got = self.storage_and_custody(state, scope, resources)
        expected = {"image": scope.image, "original_receipt": scope.original_receipt,
                    "candidate_policy": scope.candidate_policy, "active_selector": scope.active_selector}
        need(type(got) is dict and got == expected, "native image, policy or receipt binding differs")
        return got

    def teardown(self, state, scope, row):
        need(all(map(callable, (self.ledger, self.sealed_archive, self.runner_absent, self.memory_limit))),
             "native teardown readers missing")
        job, runner, name = row["id"], row.get("runner_id"), row.get("runner_name")
        need(_matches(row, {"id": job, "run_id": scope.run_id, "run_attempt": scope.attempt,
                            "head_sha": scope.head, "conclusion": "success", "status": "completed"})
             and positive(job) and positive(runner) and isinstance(name, str) and bool(name),
             "GitHub terminal job is not the exact assigned success")
        rows = self.ledger(state)
        need(type(rows) is list and all(_matches(r, {"phase": "destroyed"}) for r in rows),
             "native fleet is not independently idle")
        candidates = [r for r in rows if r.get("requested_job") == job]
        need(len(candidates) == 1, "teardown has no unambiguous ledger row")
        resource = candidates[0]
        resource_id = resource.get("id")
        need(digest(resource_id, 32) and _matches(resource, {"requested_job": job, "runner_name": name,
                  "repository": CORE.split("/")[1]}), "destroyed resource differs from GitHub")
        details = resource.get("details")
        memory = self.memory_limit(scope, row)
        need(positive(memory) and _matches(details, {
                 "run_id": scope.run_id, "workflow_id": scope.workflow_id, "runner_id": runner,
                 "image_sha256": scope.image, "memory_limit_bytes": memory,
                 "retention_custody_verified": True, "guest_payload_disposal_complete": True,
                 "image_retained_dependencies_v1": []}), "custody or approved memory bounds differ")
        report = details.get("pilot_result")
        need(_matches(report, {"resource": resource_id, "job_name": row["name"], "workflow_blob": scope.workflow_blob,
                               "cleanup": "verified", "cleanup_errors": []}) and "error" not in report
             and _matches(report.get("job"), {"id": job, "run_id": scope.run_id, "runner_id": runner,
                                              "runner_name": name, "head_sha": scope.head, "conclusion": "success"})
             and _matches(report.get("cleanup_outcome"), {
                 "schema_version": 2, "status": "verified", "logs_and_evidence": "preserved",
                 "steps": {key: "verified" for key in ("guest_stop", "guest_payload_disposal",
                                                       "runner_registration_removal")}}),
             "native job or independent cleanup differs")
        disposal = details.get("guest_payload_disposal")
        files = disposal.get("files") if type(disposal) is dict else None
        serial = files.get("serial.log") if type(files) is dict else None
        checksum = disposal.get("serial_sha256") if type(disposal) is dict else None
        archive = self.sealed_archive(resource_id)
        need(type(serial) is list and len(serial) == 3 and all(map(positive, serial)) and digest(checksum)
             and _matches(archive, {"resource": resource_id, "serial": {"identity": serial, "sha256": checksum}})
             and self.runner_absent(runner, name) is True, "sealed archive or runner removal not proved")
        return sha256(canonical({"run": scope.run_id, "attempt": scope.attempt, "job": job,
                     "runner": runner, "memory": memory, "resource": resource_id,
                     "image": scope.image, "workflow": scope.workflow_blob, "serial": serial,
                     "serial_sha256": checksum})).hexdigest()
