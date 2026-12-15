"""Serial worker and transactional reservation checks for the selected release."""

from contextlib import contextmanager
from pathlib import Path
import json
import sys
import time
import uuid

from tools.runner_fleet.custody_transition import verify_reservation_transition, verify_worker_transition
from . import release as rel
from .release import canonical, require, sha


def claim_keys(identity, name, repo):
    return (
        f"strix-serial:job:{repo}:{identity['id']}",
        f"strix-serial:name:{repo}:{identity['run_id']}:{identity['attempt']}:{name}",
    )


def claim_once(db, keys, record):
    for key in keys:
        db.execute("INSERT INTO control(key, value) VALUES(?, ?)", (key, canonical(record).decode()))


def remaining_keys(db, identity, name, repo, earlier, package):
    """An aborted VM is never a successful job or an implicit retry.

    Only a separately signed, physically reconciled pre-registration stop may
    precede a new reservation of the still unassigned job. Preserve both claims.
    """
    keys = claim_keys(identity, name, repo)
    if not earlier:
        return keys
    from .witness import STORE

    require(len(earlier) <= 2, "interrupted attempts exhausted")
    for row in earlier:
        require(row["phase"] == "destroyed" and "details" in row.keys(), "not a reconciled claim")
        if row["id"] in package.get("prelaunch", {}):
            from .pool_recovery import prelaunch

            c, _ = prelaunch(db, row, package, keys)
            require(
                all(c[k] == v for k, v in identity.items()) and c["name"] == name and c["repository"] == repo,
                "different prelaunch reservation",
            )
            keys = tuple(key + ":after:" + row["id"] for key in keys)
            continue
        if json.loads(row["details"]).get("pilot_result", {}).get("vm_stop"):
            require(package.get("pool", {}).get("continuous"), "no approved interruption policy")
            from . import pool_recovery

            keys = pool_recovery.previous(db, row, package, keys, identity, repo, name)
            continue
        require(row["phase"] == "destroyed" and row["slot"] == 0, "claim was not released")
        resource = row["id"]
        consent = package.get("interrupted", {}).get(resource)
        require(consent and consent["job"] == identity["id"], "no recovery decision for previous claim")
        raw = rel.read(STORE / (resource + ".aborted.json"))
        require(sha(raw) == consent["evidence"], "wrong recovery witness")
        witness = rel.parse(raw)
        details = json.loads(row["details"])
        claim = details["serial_claim"]
        require(
            all(claim[k] == value for k, value in identity.items())
            and claim["repository"] == repo
            and claim["name"] == name
            and witness["generation"] == claim["generation"]
            and witness["job"] == identity["id"]
            and witness["resource"] == resource
            and witness["vm_absent"] is True
            and witness["phase"] == "aborted"
            and witness["invocation"] == details["interrupted_boot"]["invocation"]
            and details["interrupted_boot"]["evidence"] == consent["evidence"]
            and details["interrupted_boot"]["phase"] == "before_registration"
            and "runner_id" not in details
            and "job" not in details["pilot_result"]
            and details["direct_recovery"]["runner_absent"] is True
            and details["direct_recovery"]["guest_payload_disposed"] is True
            and details["image_reference_v1"]["state"] == "released"
            and details["retention_custody_verified"] is True,
            "previous boot may have executed",
        )
        events = db.execute("SELECT id,kind FROM events WHERE resource=? ORDER BY id", (resource,)).fetchall()
        require(
            [e[1] for e in events]
            == [
                "reserved",
                "starting",
                "uncertain",
                "uncertain",
                "cleaning",
                "cleaning",
                "cleaning",
                "destroyed",
            ]
            and events[0][0] == witness["reservation"]
            and events[-1][0] == consent["released"],
            "previous enrollment not excluded",
        )
        for key in keys:
            (saved,) = db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
            require(
                json.loads(saved) == claim | dict(resource=resource, reservation=witness["reservation"]),
                "interrupted claim index changed",
            )
        keys = tuple(key + ":after:" + resource for key in keys)
    return keys


def check_guest(observation, resource, pins):
    expected = {
        "resource": resource["id"],
        "slot": resource["slot"],
        "image_sha256": pins["sha256"],
        "image_source_sha": pins["source_sha"],
        **{k: pins[k] for k in ("controller_sha256", "recipe_sha256", "tool_closure_sha256")},
    }
    rest = ("rust_closure_sha256", "builder_archive_sha256", "quality_closure_sha256")
    require(
        canonical(observation["instance"]) == canonical(expected)
        and all(observation[k] == pins[k] for k in rest),
        "guest did not load all eight pins",
    )
    return {"instance": expected, **{k: observation[k] for k in rest}}


def state_for(base, guard):
    """Keep native transaction boundaries, references, schema and reservation logic."""

    class SerialState(base):
        requesting = False

        def reserve(self, job, capacity=2, details=None, binding=None):
            require(
                not self.requesting
                and capacity == 2
                and binding is None
                and guard.worker_proof is not None
                and details is not None
                and details["direct_batch"] is None
                and details["workflow_id"] == guard.route.workflow_id
                and details["image_path"] == str(guard.image)
                and details["image_sha256"] == guard.digest
                and details["run_id"] == guard.identity["run_id"]
                and job["repository"] == guard.repo
                and all(
                    job[k] == guard.job[k]
                    for k in ("id", "run_id", "run_attempt", "head_sha", "labels", "name", "status")
                )
                and job["status"] == "queued"
                and not job.get("runner_name")
                and job.get("runner_id") in (None, 0),
                "changed reservation request",
            )
            self.requesting = True
            try:
                return super().reserve(job, details=details | {"serial_claim": guard.scope()})
            finally:
                self.requesting = False

        @contextmanager
        def transaction(self):
            with super().transaction():
                if not self.requesting:
                    yield
                    return
                require(self.db.in_transaction, "native reservation transaction missing")
                guard.reservation(self)
                yield
                rows = self.active()
                require(len(rows) == 1, "serial capacity changed")
                (row,) = rows
                require(
                    row["slot"] == 0
                    and row["phase"] == "reserved"
                    and row["requested_job"] == guard.identity["id"]
                    and row["repository"] == guard.repo
                    and row["details"]["serial_claim"] == guard.scope(),
                    "pending reservation drift",
                )
                (event,) = self.db.execute(
                    "SELECT id FROM events WHERE resource=? AND kind='reserved'", (row["id"],)
                ).fetchall()
                guard.reservation_id = event[0]
                receipt = guard.scope() | {"reservation": event[0], "resource": row["id"]}
                claim_once(self.db, guard.keys, receipt)
                guard.verify_selected()
                require(time.monotonic() - guard.checked < 30, "expired reservation observation")

    return SerialState


class SerialAdmission:
    def __init__(self, route, job, workflow, verify_live, *, ordinary):
        self.route = route
        self.repo = route.repository.removeprefix("newdarwindev/")
        self.job = job
        self.identity = dict(
            id=job["id"],
            run_id=job["run_id"],
            attempt=job["run_attempt"],
            workflow_id=route.workflow_id,
            head_sha=job["head_sha"],
        )
        self.workflow = workflow
        self.keys = claim_keys(self.identity, job["name"], self.repo)
        self.ordinary = ordinary
        self.verify_live = verify_live
        self.generation = uuid.uuid4().hex
        self.worker_proof = self.reservation_id = self.state = None
        self.package = rel.verify()
        self.release_sha = sha(canonical(self.package))

    def scope(self):
        return self.identity | dict(
            generation=self.generation,
            repository=self.repo,
            workflow=self.workflow,
            label=self.job["labels"][0],
            name=self.job["name"],
            release=self.release_sha,
        )

    def verify_selected(self):
        require(rel.verify() == self.package, "release selection changed")

    def verify_request(self, args, dispatcher):
        require(
            dispatcher == rel.BASE / "tools/strix_pilot.py"
            and args.routes_path == rel.ROUTES
            and self.route == args.route
            and args.job_id == self.identity["id"]
            and args.run_id == self.identity["run_id"]
            and self.workflow in (self.route.workflow_blob, *self.route.additional_workflow_blobs),
            "worker selection differs",
        )
        self.verify_selected()

    def open_state(self, base, directory):
        require(
            directory == rel.STATE
            and base.__module__ == "runner_fleet.state"
            and Path(sys.modules[base.__module__].__file__) == rel.SUPPORT / "runner_fleet/state.py",
            "wrong native state implementation",
        )
        self.state = self.state_type(base)(directory)
        return self.state

    def state_type(self, base):
        require("pool" not in self.package, "pool requires measured capacity")
        return state_for(base, self)

    def check_idle(self, state):
        require(state is self.state and not state.active(), "unreconciled capacity claim")
        self.check_prior(state)
        self.check_slots(state, rel.observe("idle"), {})

    def check_prior(self, state):
        prior = state.db.execute(
            "SELECT * FROM resources WHERE repository=? AND requested_job=? ORDER BY created",
            (self.repo, self.job["id"]),
        ).fetchall()
        self.keys = remaining_keys(state.db, self.identity, self.job["name"], self.repo, prior, self.package)
        require(all(state.get(k) is None for k in self.keys), "job already claimed")

    def check_slots(self, state, current, live):
        recovery = rel.parse(rel.read(rel.RUNTIME / self.package["recovery"]["file"]))
        for slot, owner in enumerate(current["owners"]):
            latest = state.db.execute(
                "SELECT * FROM resources WHERE slot=? ORDER BY created DESC LIMIT 1",
                (slot,),
            ).fetchone()
            if latest and latest["id"] in self.package.get("prelaunch", {}):
                from .pool_recovery import prelaunch

                c = json.loads(latest["details"])["serial_claim"]
                keys = claim_keys(c, c["name"], c["repository"])
                _, previous = prelaunch(state.db, latest, self.package, keys)
                require(slot not in live and owner == previous, "prelaunch owner changed")
                latest = state.db.execute(
                    "SELECT * FROM resources WHERE slot=? ORDER BY created DESC LIMIT 1 OFFSET 1", (slot,)
                ).fetchone()
                require(latest and latest["phase"] == "destroyed", "unresolved previous owner")
            require(latest and owner[0] == latest["id"], "slot owner and ledger disagree")
            if slot in live:
                self.check_peer(live[slot], current, slot)
                continue
            if owner == recovery["owners"][slot]:
                continue
            require(slot in self.package["slots"], "a held slot changed")
            from .witness import STORE, check_stop
            from .proof import cleanup_verified

            prior = json.loads(latest["details"])
            start = rel.parse(rel.read(STORE / (owner[0] + ".start.json")))
            stop = rel.parse(rel.read(STORE / (owner[0] + ".stop.json")))
            result = prior["pilot_result"]
            require(
                start == result["vm_start"]
                and stop == result["vm_stop"]
                and start["owner"] == owner
                and start["generation"] == prior["serial_claim"]["generation"]
                and cleanup_verified(dict(latest) | {"details": prior})
                and prior["image_reference_v1"]["state"] == "released"
                and prior["guest_payload_disposal_complete"] is True
                and prior["retention_custody_verified"] is True,
                "prior claim not released",
            )
            check_stop(start, stop, stop["events"])

    def live(self):
        self.checked = time.monotonic()
        self.verify_selected()
        self.verify_live(self.route, self.job, self.workflow)
        require(time.monotonic() - self.checked < 30, "stale live observation")

    def worker(self, state, job, workflow, image, digest, receipt):
        require(
            state is self.state
            and self.worker_proof is None
            and workflow == self.workflow
            and all(
                job[k] == self.job[k]
                for k in ("id", "run_id", "run_attempt", "head_sha", "name", "labels", "status")
            )
            and job["status"] == "queued",
            "worker job changed",
        )
        self.image, self.digest, self.receipt = image, digest, receipt
        self.live()
        if self.ordinary:
            require(
                receipt is not None and not receipt.test_only and receipt.sha256 == rel.IMAGE,
                "no sealed production receipt",
            )
            receipt.check_identity(image)
            verify = verify_worker_transition
            if "pool" in self.package:
                from .pool_transition import verify_worker_transition as verify
            self.worker_proof = verify(
                *rel.transition_facts(state, self.package, image, digest, self.identity)
            )
        else:
            require(
                receipt is None and digest == self.package["aux_images"][str(self.route.workflow_id)],
                "unreviewed auxiliary image",
            )
            self.worker_proof = sha(canonical(self.scope()))

    def reservation(self, state):
        self.check_idle(state)
        self.live()
        if self.ordinary:
            self.receipt.check_identity(self.image)
            verify = verify_reservation_transition
            if "pool" in self.package:
                from .pool_transition import verify_reservation_transition as verify
            verify(
                self.worker_proof,
                *rel.transition_facts(state, self.package, self.image, self.digest, self.identity),
            )
        else:
            require(
                self.worker_proof == sha(canonical(self.scope()))
                and self.digest == self.package["aux_images"][str(self.route.workflow_id)],
                "auxiliary claim changed",
            )

    def observe_vm(self, phase, resource):
        require(
            resource["slot"] == 0
            and resource["details"]["serial_claim"] == self.scope()
            and self.reservation_id,
            "missing VM claim",
        )
        return rel.observe(
            phase,
            resource["id"],
            self.generation,
            self.identity["id"],
            self.identity["attempt"],
            self.identity["run_id"],
            self.reservation_id,
        )

    def guest_readback(self, machine, resource, pins):
        from runner_fleet.single_probe import GUEST_SCRIPT

        response = machine.ssh(resource, GUEST_SCRIPT, timeout=60)
        return check_guest(json.loads(response.stdout), resource, pins)

    def revalidate(self, resource):
        receipt = self.scope() | {"resource": resource["id"], "reservation": self.reservation_id}
        require(all(self.state.get(key) == receipt for key in self.keys), "claim continuity lost")
        self.live()
