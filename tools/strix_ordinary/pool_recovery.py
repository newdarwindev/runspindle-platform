"""Reconcile an isolated guest stopped before it could start a listener.

An interrupted boot has its own durable claim. It never becomes a successful
execution. Both its independent stop and its complete history are prerequisites
to issuing a new claim for the still queued, unassigned job.
"""

import json

from tools import strix_pilot as pilot
from . import release as rel, proof, admission
from .release import require

TRANSIENT = ("GitHubUnavailable", "GitHubRateLimited")
STEPS = dict(guest_stop="verified", guest_payload_disposal="verified")


def interrupted(row):
    d = row["details"]
    result = d.get("pilot_result", {})
    return (
        result.get("error") in TRANSIENT
        and "runner_id" not in d
        and "job_observation" not in d
        and "job" not in result
        and "vm_start" in result
        and "vm_stop" in result
        and "guest_pins" in d
    )


def recovery(row):
    d = row["details"]
    result = d["pilot_result"]
    return dict(
        resource=row["id"],
        runner_name=row["runner_name"],
        job_id=row["requested_job"],
        generation=d["serial_claim"]["generation"],
        invocation=result["vm_stop"]["invocation"],
        original_report=rel.sha(rel.canonical(result)),
        unassigned=True,
        absent=True,
    )


def pending(row):
    if not interrupted(row):
        return False
    result = row["details"]["pilot_result"]
    return (
        result["cleanup"] == result["cleanup_outcome"]["status"] == "uncertain"
        and result["cleanup_outcome"]["steps"] == STEPS | dict(runner_registration_removal="uncertain")
        and result["cleanup_errors"] in [["runner cleanup: " + item] for item in TRANSIENT]
    )


def unassigned(job, claim):
    require(
        job["id"] == claim["id"]
        and job["run_id"] == claim["run_id"]
        and job["head_sha"] == claim["head_sha"]
        and job["run_attempt"] == claim["attempt"]
        and job["name"] == claim["name"]
        and job["labels"] == [claim["label"]]
        and job["status"] == "queued"
        and job["conclusion"] is None
        and job["completed_at"] is None
        and job["runner_id"] in (0, None)
        and not job["runner_name"]
        and job["steps"] == [],
        "job was already assigned or changed",
    )


def physical(db, row, package, *, released):
    from .witness import check_stop

    d = row["details"]
    c = d["serial_claim"]
    report = d["pilot_result"]
    a, b = report["vm_start"], report["vm_stop"]
    history = [
        tuple(v) for v in db.execute("select id,kind from events where resource=? order by id", (row["id"],))
    ]
    kinds = [k for _, k in history]
    uncertain = pending(row)
    end = (["uncertain"] if uncertain else []) + (["destroyed"] if released else [])
    require(
        interrupted(row)
        and row["phase"] == ("destroyed" if released else "uncertain")
        and (uncertain or released)
        and kinds
        == ["reserved", "starting", "starting", "isolated", "isolated", "cleaning", "cleaning"] + end
        and a["reservation"] == history[0][0]
        and not any(k in d for k in ("direct_recovery", "registration_recovery"))
        and (
            "prelistener_recovery" not in d
            if not released or not uncertain
            else d.get("prelistener_recovery") == recovery(row)
        )
        and (uncertain or proof.cleanup_verified(row))
        and row["slot"] == a["slot"] == c["slot"] in range(4)
        and row["id"] == a["resource"] == a["owner"][0]
        and row["runner_name"] == "runspindle-fleet-" + row["id"]
        and row["requested_job"] == c["id"] == a["job"]
        and row["repository"] == c["repository"] == report["repository"].removeprefix("newdarwindev/")
        and c["workflow_id"] == d["workflow_id"]
        and c["workflow"] == report["workflow_blob"]
        and c["name"] == report["job_name"]
        and c["run_id"] == a["run"] == d["run_id"]
        and c["attempt"] == a["attempt"]
        and c["generation"] == a["generation"]
        and a["invocation"] == b["invocation"]
        and b["phase"] == "stop"
        and b["start_digest"] == rel.sha(rel.canonical(a))
        and d["retention_custody_verified"] is True
        and d["guest_payload_disposal_complete"] is True
        and d["image_retained_dependencies_v1"] == []
        and d["image_reference_v1"]["state"] == ("released" if released else "uncertain")
        and (not released or d["image_reference_audit"] is True)
        and d["image_sha256"] == package["pins"]["sha256"] == rel.IMAGE
        and d["guest_pins"] == admission.check_guest(report["guest_pins"], row, package["pins"]),
        "unproven pre-listener stop",
    )
    check_stop(a, b, b["events"])
    proof.sealed_payload(row)
    return history


def prelaunch(db, row, package, keys):
    """Check signed proof that a specific reservation never transferred ownership.

    A missing start receipt alone proves nothing. The original physical owner
    must be unchanged, with separate root observations before and after disposal.
    The dispatcher can consume a release decision but cannot issue one.
    """
    from .witness import STORE

    resource = row["id"]
    decision = package.get("prelaunch", {}).get(resource)
    require(decision and package["pool"]["continuous"], "unsigned prelaunch decision")
    d = json.loads(row["details"])
    c = d["serial_claim"]
    report = d["pilot_result"]
    require(
        decision["details"] == rel.sha(rel.canonical(d))
        and decision["job"] == c["id"] == row["requested_job"]
        and c["slot"] == row["slot"] in range(4)
        and c["repository"] == row["repository"]
        and c["release"] == decision["release"]
        and row["phase"] == "destroyed"
        and row["runner_name"] == "runspindle-fleet-" + resource
        and report["resource"] == resource
        and report["cleanup"] == "uncertain"
        and not {"runner_id", "vm_start", "job_observation", "guest_pins"}.intersection(d)
        and not {"job", "vm_start", "vm_stop", "guest_pins"}.intersection(report)
        and d["prelaunch_unassigned"] is True
        and d["image_sha256"] == package["image"] == rel.IMAGE
        and d["image_reference_v1"]["state"] == "released"
        and d["image_reference_audit"] is True
        and d["retention_custody_verified"] is True
        and d["guest_payload_disposal_complete"] is True
        and d["image_retained_dependencies_v1"] == [],
        "changed prelaunch record",
    )
    events = db.execute("SELECT id,kind FROM events WHERE resource=? ORDER BY id", (resource,)).fetchall()
    require(
        [x[1] for x in events]
        == ["reserved", "starting", "uncertain", "cleaning", "cleaning", "cleaning", "destroyed"]
        and events[-1][0] == decision["released"],
        "unexpected prelaunch history",
    )
    for key in keys:
        saved = db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
        require(
            saved is not None
            and json.loads(saved[0]) == c | dict(resource=resource, reservation=events[0][0]),
            "changed prelaunch index",
        )
    for phase in ("start", "stop"):
        try:
            (STORE / (resource + "." + phase + ".json")).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("conflicting guest receipt")
    observations = []
    for phase in ("before", "after"):
        raw = rel.read(STORE / (resource + ".prelaunch-" + phase + ".json"))
        require(rel.sha(raw) == decision[phase] == d["prelaunch_" + phase], "changed prelaunch proof")
        obs = rel.parse(raw)
        require(
            obs["phase"] == "prelaunch-" + phase
            and obs["resource"] == resource
            and obs["owner"] == decision["owner"]
            and obs["owner"][0] != resource
            and obs["generation"] == c["generation"]
            and obs["reservation"] == events[0][0]
            and obs["vm_absent"] is True
            and obs["claim"] == c
            and obs["job"] == c["id"]
            and obs["run"] == c["run_id"]
            and obs["slot"] == c["slot"]
            and obs["release"] == c["release"]
            and obs["report"] == rel.sha(rel.canonical(report)),
            "prelaunch witness mismatch",
        )
        observations.append(obs)
    before, after = observations
    require(
        before["checked_ns"] < after["checked_ns"]
        and before["boot"] == after["boot"]
        and after["files"] == {}
        and set(before["files"]) == {"disk.qcow2", "seed.iso"}
        and {key: v[:3] for key, v in before["files"].items()} == d["guest_payload_disposal"]["files"],
        "unverified prelaunch disposal",
    )
    return c, decision["owner"]


def previous(db, row, package, keys, identity, repo, name):
    row = dict(row) | dict(details=json.loads(row["details"]))
    d = row["details"]
    c = d["serial_claim"]
    require(
        package["pool"].get("continuous")
        and all(c[k] == v for k, v in identity.items())
        and c["name"] == name
        and c["repository"] == repo,
        "different interrupted job",
    )
    hist = physical(db, row, package, released=True)
    require(
        c["release"] == rel.sha(rel.canonical(package))
        or package.get("unassigned", {}).get(row["id"])
        == dict(
            job=identity["id"],
            released=hist[-1][0],
            release=c["release"],
            evidence=rel.sha(rel.canonical(d["pilot_result"])),
        ),
        "no signed decision for a prior release",
    )
    for key in keys:
        (saved,) = db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
        require(
            json.loads(saved) == c | dict(reservation=hist[0][0], resource=row["id"]),
            "interrupted index changed",
        )
    return tuple(key + ":after:" + row["id"] for key in keys)


def reconcile(state, row, routes, package):
    """Called under the manager lock after all guests have stopped. Never retry a write."""
    d = row["details"]
    c = d["serial_claim"]
    repo = "newdarwindev/" + row["repository"]
    (route,) = [r for r in routes if r.repository == repo and r.workflow_id == c["workflow_id"]]
    require(
        pending(row)
        and c["release"] == rel.sha(rel.canonical(package))
        and rel.verify() == package
        and pilot.is_shared_validation_route(route)
        and c["workflow"] in (route.workflow_blob, *route.additional_workflow_blobs),
        "different pool generation",
    )

    def verify():
        require(
            rel.live_snapshot(package, "idle")["owners"][row["slot"]] == d["pilot_result"]["vm_stop"]["owner"]
            and row in state.active(),
            "slot owner changed",
        )
        job = pilot.api("GET", f"/repos/{repo}/actions/jobs/{row['requested_job']}")
        unassigned(job, c)
        observed, _ = proof.ledger_row(route, job, package, pending=True)
        require(observed == row, "claim changed")
        return job

    verify()
    physical(state.db, row, package, released=False)
    # Configuration can succeed before GitHub refuses the readback.
    # An offline runner is never allowed to start before its registration
    # was committed. Match name, label and ID immediately before removal.
    path = f"/repos/{repo}/actions/runners"
    listed = pilot.inventory(pilot.api, path, "runners")
    offline = None
    if listed:
        (guest,) = listed
        offline = guest["id"]
        require(
            type(offline) is int
            and offline > 0
            and guest["name"] == row["runner_name"]
            and guest["status"] == "offline"
            and guest["busy"] is False
            and guest.get("ephemeral", True) is True
            and [(v["name"], v["type"]) for v in guest["labels"]] == [(c["label"], "custom")],
            "runner is not the idle offline registration",
        )
        verify()
        pilot.remove_owned_runner(repo, row["runner_name"], c["label"], offline)
    require(not pilot.inventory(pilot.api, path, "runners"), "runner remains")
    job = verify()
    require(rel.verify() == package, "selection changed")
    state.update(row, "destroyed", prelistener_recovery=recovery(row), offline_registration_removed=offline)
    final, _ = proof.ledger_row(route, job, package)
    history = physical(state.db, final, package, released=True)
    return dict(
        job=job["id"],
        released=history[-1][0],
        release=c["release"],
        evidence=recovery(row)["original_report"],
    )
