"""Correlate an exact Actions job with a single committed claim and physical stop."""

from contextlib import closing
import json
import sqlite3

from . import release as rel
from .admission import remaining_keys
from .ordinary_archive_wire import verify_record, privileged_receipt
from .release import require
from .witness import STORE, check_stop

CHECKER_SHA = "04c324416e087b1439ede79d4ab514f7587a0101d8cb51358e7de8fccbce218f"


def ledger_row(route, job, package=None, *, pending=False):
    repo = route.repository.removeprefix("newdarwindev/")
    with closing(sqlite3.connect((rel.STATE / "fleet.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        *earlier, row = db.execute(
            "SELECT * FROM resources WHERE repository=? AND requested_job=? ORDER BY created",
            (repo, job["id"]),
        ).fetchall()
        data = dict(row)
        details = data["details"] = json.loads(row["details"])
        claim = details["serial_claim"]
        key = dict(
            id=job["id"],
            run_id=job["run_id"],
            attempt=job["run_attempt"],
            workflow_id=route.workflow_id,
            head_sha=job["head_sha"],
        )
        require(
            all(claim[k] == v for k, v in key.items())
            and claim["repository"] == repo
            and claim["name"] == job["name"]
            and job["labels"] == [claim["label"]],
            "job was not the intended claim",
        )
        (event,) = db.execute(
            "SELECT id FROM events WHERE resource=? AND kind='reserved'", (row["id"],)
        ).fetchall()
        require(
            db.execute(
                "SELECT count(*) FROM events WHERE resource=? AND kind='destroyed'", (row["id"],)
            ).fetchone()[0]
            == (0 if pending else 1),
            "missing original release event",
        )
        receipt = claim | {"resource": row["id"], "reservation": event[0]}
        for name in remaining_keys(
            db, key, job["name"], repo, earlier, (package or rel.verify()) if earlier else {}
        ):
            (saved,) = db.execute("SELECT value FROM control WHERE key=?", (name,)).fetchone()
            require(json.loads(saved) == receipt, "claim index changed")
        return data, receipt


def registration_pending(row):
    details = row["details"]
    result = details["pilot_result"]
    steps = result["cleanup_outcome"]["steps"]
    return (
        result["cleanup"] == result["cleanup_outcome"]["status"] == "uncertain"
        and steps
        == dict(
            guest_stop="verified", guest_payload_disposal="verified", runner_registration_removal="uncertain"
        )
        and len(result["cleanup_errors"]) == 1
        and result["cleanup_errors"][0]
        in {
            "runner cleanup: GitHubRateLimited",
            "runner cleanup: GitHubUnavailable",
            "runner cleanup: GitHubRejected",
            "runner cleanup: RunnerCleanupPending",
        }
        and result.get("job", {}).get("runner_id") == details.get("runner_id")
        and type(details.get("runner_id")) is int
        and details["runner_id"] > 0
    )


def cleanup_verified(row):
    details = row["details"]
    result = details["pilot_result"]
    if result["cleanup"] == result["cleanup_outcome"]["status"] == "verified":
        return result["cleanup_errors"] == [] and result["cleanup_outcome"]["steps"] == dict(
            guest_stop="verified", guest_payload_disposal="verified", runner_registration_removal="verified"
        )
    if "prelistener_recovery" in details:
        from . import pool_recovery

        return pool_recovery.pending(row) and details["prelistener_recovery"] == pool_recovery.recovery(row)
    return registration_pending(row) and details.get("registration_recovery") == {
        "runner_id": details["runner_id"],
        "runner_name": row["runner_name"],
        "job_id": row["requested_job"],
        "resource": row["id"],
        "absent": True,
        "generation": details["serial_claim"]["generation"],
        "invocation": result["vm_stop"]["invocation"],
        "original_report": rel.sha(rel.canonical(result)),
    }


def check_result(row, claim, job, workflow, pins, *, allow_failure=False, pending=False):
    details = row["details"]
    result = details["pilot_result"]
    require(
        row["phase"] == ("uncertain" if pending else "destroyed")
        and type(row["slot"]) is int
        and row["slot"] in range(4)
        and row["slot"] == claim.get("slot", 0)
        and job["status"] == "completed"
        and (
            job["conclusion"] == "success"
            or (allow_failure and job["conclusion"] in ("failure", "timed_out", "cancelled"))
        )
        and job["runner_id"] == details["runner_id"] > 0
        and job["runner_name"] == row["runner_name"] == "runspindle-fleet-" + row["id"]
        and result["workflow_blob"] == workflow == claim["workflow"]
        and result["job_name"] == job["name"]
        and "error" not in result
        and all(
            result["job"][key] == job[key]
            for key in ("id", "head_sha", "run_id", "runner_name", "runner_id", "conclusion")
        ),
        "assignment or execution not confirmed",
    )
    require(
        (registration_pending(row) if pending else cleanup_verified(row))
        and details["retention_custody_verified"] is True
        and details["guest_payload_disposal_complete"] is True
        and details["image_retained_dependencies_v1"] == []
        and details["image_reference_v1"]["state"] == ("uncertain" if pending else "released")
        and (pending or details["image_reference_audit"] is True),
        "cleanup not verified",
    )
    if pins is not None:
        from .admission import check_guest

        require(
            details["image_sha256"] == pins["sha256"] == rel.IMAGE
            and details["guest_pins"] == check_guest(result["guest_pins"], row, pins),
            "guest proof differs from released image",
        )
    start, stop = result["vm_start"], result["vm_stop"]
    require(
        start["resource"] == row["id"]
        and start["slot"] == row["slot"]
        and start["owner"][0] == row["id"]
        and start["job"] == job["id"]
        and start["run"] == job["run_id"]
        and start["attempt"] == job["run_attempt"]
        and start["reservation"] == claim["reservation"]
        and start["generation"] == claim["generation"]
        and start["invocation"] == stop["invocation"]
        and stop["phase"] == "stop"
        and stop["start_digest"] == rel.sha(rel.canonical(start)),
        "VM evidence mismatch",
    )
    check_stop(start, stop, stop["events"])


def sealed_payload(row):
    result = row["details"]["pilot_result"]
    for phase in ("start", "stop"):
        path = STORE / (row["id"] + "." + phase + ".json")
        require(rel.read(path) == rel.canonical(result["vm_" + phase]), "independent witness changed")
    serial = row["details"]["guest_payload_disposal"]["serial_sha256"]
    verify_record(row, serial, lambda resource: privileged_receipt(resource, CHECKER_SHA))
    return serial


def teardown(route, job, workflow, pins, *, package=None, allow_failure=False):
    row, claim = ledger_row(route, job, package)
    check_result(row, claim, job, workflow, pins, allow_failure=allow_failure)
    result = row["details"]["pilot_result"]
    serial = sealed_payload(row)
    record = dict(
        job=job["id"],
        name=job["name"],
        run=job["run_id"],
        attempt=job["run_attempt"],
        sha=job["head_sha"],
        workflow=workflow,
        runner_id=job["runner_id"],
        runner=job["runner_name"],
        resource=row["id"],
        reservation=claim["reservation"],
        generation=claim["generation"],
        invocation=result["vm_start"]["invocation"],
        serial_sha256=serial,
        image=row["details"]["image_sha256"],
        started=row["created"],
        released=row["updated"],
        url=job["html_url"],
    )
    if "slot" in claim:
        require(
            package
            and "pool" in package
            and row["slot"] in package["slots"]
            and claim["limit"] == row["details"]["memory_limit_bytes"]
            and job["started_at"]
            and job["completed_at"],
            "pool receipt mismatch",
        )
        record.update(
            slot=row["slot"],
            wave=claim["wave"],
            limit=claim["limit"],
            release=claim["release"],
            peak=result.get("guest_memory_peak_bytes"),
            start_us=result["vm_start"]["monotonic_us"],
            stop_us=result["vm_stop"]["monotonic_us"],
            boot=result["vm_start"]["boot"],
            assigned_at=job["started_at"],
            finished_at=job["completed_at"],
            conclusion=job["conclusion"],
        )
    else:
        require(row["slot"] == 0, "unapproved serial slot")
    return record


def pool_order(completed):
    ordered = sorted(completed, key=lambda r: r["started"])
    for field in ("job", "name", "runner_id", "resource", "generation", "invocation", "reservation"):
        require(len({r[field] for r in ordered}) == len(ordered), "duplicate pool identity")
    for slot in range(4):
        serial_order([item for item in ordered if item.get("slot", 0) == slot])
    require(all(r.get("slot", 0) in range(4) for r in ordered), "unknown slot")
    for i, row in enumerate(ordered):
        for peer in ordered[:i]:
            if peer["released"] >= row["started"]:
                require(
                    "wave" in row
                    and row["wave"] == peer.get("wave")
                    and row["release"] == peer.get("release"),
                    "overlap outside same approved group",
                )
    return ordered


def serial_order(completed):
    ordered = sorted(completed, key=lambda r: r["started"])
    for field in ("job", "name", "runner_id", "resource", "generation", "invocation", "reservation"):
        require(len({r[field] for r in ordered}) == len(ordered), "duplicate serial identity")
    require(
        all(item["started"] < item["released"] for item in ordered)
        and all(a["released"] < b["started"] for a, b in zip(ordered, ordered[1:])),
        "overlapping VM reservations",
    )
    return ordered
