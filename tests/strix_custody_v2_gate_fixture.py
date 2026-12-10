"""Detached v2 integration fixtures, never a live root issuer/bootstrap."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from tools import strix_pilot as worker
from tools.runner_fleet.backend import VerifiedImageReceipt

SUPPORT_BASE = "ca221100fa41117f9d8e1b98b05acef885b0e7ff"
SUPPORT_INTEGRATION = "07b2fdd7555c593e93c5eb57c02d60aacdaef547"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha(payload):
    return hashlib.sha256(payload).hexdigest()


def denied(op, exception, message):
    try:
        op()
    except exception as error:
        chain = []
        while error is not None:
            chain.append(str(error))
            error = error.__cause__
        require(any(message in detail for detail in chain), ("wrong denial", chain))
    else:
        raise RuntimeError("unsafe acceptance: " + message)


def main(path):
    support = Path(path).resolve(strict=True)
    require(subprocess.check_output(
        ["git", "-C", str(support), "rev-parse", "HEAD"], text=True,
    ).strip() == SUPPORT_INTEGRATION, "fixture must be the exact paired custody-support draft")
    require(subprocess.check_output(
        ["git", "-C", str(support), "rev-parse", "HEAD^"], text=True,
    ).strip() == SUPPORT_BASE, "fixture custody-support base differs")
    require(not subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(support), "status", "--porcelain", "--untracked-files=all"],
        text=True,
    ).strip(), "custody-support fixture has unreviewed overlays")
    sys.path.insert(0, str(support / "tools"))
    from runner_fleet.custody_transition import canonical
    from runner_fleet.custody_transition_gate import TransitionGate, job_identity
    from runner_fleet import custody_transition_gate, state as state_module
    from runner_fleet.image_maintenance import (
        EXTERNAL_PARTICIPANTS, LOCK_BYTES_PREFIX, PROTOCOL, VERSION,
        ImageMaintenance, source_fingerprints,
    )
    from runner_fleet.stage_image import (
        PINNED_DONOR_PINS, ReadOnlyStagingLedger, stage_image,
    )
    from runner_fleet.state import SchemaRejected, State

    def seal_fixture_mode(path, owner, mode):
        info = path.lstat()
        require(info.st_uid == owner and info.st_mode & 0o777 == mode, "fixture mode differs")

    with tempfile.TemporaryDirectory(prefix="core-v2-gates-") as directory:
        root = Path(directory) / "custody"
        root.mkdir(mode=0o700)
        images = root / "images"
        images.mkdir(mode=0o700)
        lock = images / ".image-maintenance.lock"
        lock.write_bytes(LOCK_BYTES_PREFIX + b"0123456789abcdef0123456789abcdef\n")
        lock.chmod(0o660)
        st = lock.stat()
        legacy_worker = root / "old-fixture-dispatcher.py"
        legacy_worker.write_bytes(b"# separately attested old fixture\n")
        policy = {
            "protocol": PROTOCOL, "version": VERSION, "lock_path": str(lock),
            "lock_identity": {
                "device": st.st_dev, "inode": st.st_ino, "uid": st.st_uid,
                "gid": st.st_gid, "mode": 0o660, "sha256": sha(lock.read_bytes()),
            },
            "source_participants": source_fingerprints() | {
                "dispatcher": sha(legacy_worker.read_bytes()),
            },
            "external_participants": {name: sha(name.encode()) for name in EXTERNAL_PARTICIPANTS},
        }
        policy_path = images / ".image-maintenance.json"
        policy_path.write_bytes(canonical(policy))
        policy_path.chmod(0o400)
        maintenance = ImageMaintenance.for_test(root, owner_uid=os.geteuid(), group_gid=os.getegid())
        donor = images / "fixture-donor.qcow2"
        donor.write_bytes(b"deterministic disposable image data; never booted")
        donor.chmod(0o444)
        image_sha = sha(donor.read_bytes())
        pins = dict(PINNED_DONOR_PINS) | {"sha256": image_sha}
        donor_manifest = images / "fixture-donor.json"
        donor_manifest.write_bytes(canonical({"candidate_path": str(donor), **pins}))
        donor_manifest.chmod(0o444)
        state = State(root / "state")
        try:
            state.image_maintenance = maintenance
            with patch.object(maintenance, "seal_file", side_effect=seal_fixture_mode):
                image, manifest = stage_image(
                    donor, donor_manifest, state=ReadOnlyStagingLedger(state.directory),
                    maintenance=maintenance, expected_pins=pins, ordinary_generation=True,
                )
            qualification = image.parent / "qualification.json"
            original = qualification.read_bytes()
            original_manifest = manifest.read_bytes()
            original_policy = policy_path.read_bytes()
            v1 = json.loads(original)
            previous = {"receipt_sha256": sha(original), "dispatcher_sha256": policy["source_participants"]["dispatcher"],
                        "writer_policy_sha256": v1["writer_policy_sha256"]}
            dispatcher = Path(worker.__file__).resolve(strict=True)
            state_source = Path(state_module.__file__).resolve(strict=True)
            gate_source = Path(custody_transition_gate.__file__).resolve(strict=True)
            candidate_policy = deepcopy(policy)
            candidate_policy["source_participants"]["dispatcher"] = sha(dispatcher.read_bytes())
            candidate_policy["source_participants"]["state"] = sha(state_source.read_bytes())
            candidate = {
                "dispatcher_sha256": sha(dispatcher.read_bytes()),
                "verifier_sha256": sha(canonical({
                    gate_source.name: sha(gate_source.read_bytes()),
                    "custody_transition.py": sha(gate_source.with_name("custody_transition.py").read_bytes()),
                })),
                "writer_policy_sha256": sha(canonical(candidate_policy)),
            }
            preserved = {k: v1[k] for k in ("image_sha256", "image_identity", "manifest_sha256", "manifest_identity",
                                           "directory_identity", "custody_lock", "legacy_boundary")}
            record = {"version": 2, "scope": "strix-ordinary-serial", "epoch": 1,
                      "predecessor": previous, "candidate": candidate, "preserved": preserved}
            payload = canonical(record)
            selector = canonical({
                "epoch": 1, "record_sha256": sha(payload),
                "legacy_receipt_sha256": sha(original),
                "legacy_dispatcher_sha256": previous["dispatcher_sha256"],
                **candidate,
                "job_cohort": {"repository": "newdarwindev/runspindle-core", "run_id": 500,
                               "attempt": 1, "workflow_id": 600, "head_sha": "d" * 40, "job_ids": [41, 42]},
            })
            v2 = images / "dispatcher-transition-v2"
            v2.mkdir(mode=0o700)
            selected = v2 / "selection.json"
            candidate_file = v2 / "writer-policy.json"
            transition_file = v2 / ("sha256-" + sha(payload) + ".json")

            def publish_fixture(file, value):
                with file.open("xb") as out:
                    out.write(value)
                file.chmod(0o444)

            gate = TransitionGate(dispatcher, state_source, sha(selector))
            state.ordinary_custody_transition = gate
            raw_job = {"id": 41, "repository": "runspindle-core", "run_attempt": 1, "head_sha": "d" * 40}
            details = {"image_path": str(image), "image_sha256": image_sha, "run_id": 500, "workflow_id": 600}
            identity = job_identity(raw_job, 500, 600, "newdarwindev/runspindle-core")

            def preflight(job=identity):
                return worker.require_root_image_maintenance_coordination(state, image, image_sha, job)

            def reserve(proof, job=raw_job, data=details):
                proof_image = VerifiedImageReceipt._verify_for_test(image, image_sha, owner_uid=os.geteuid())
                return worker.reserve_direct_job(state, job, data, {}, proof_image, custody_proof=proof)

            # Crash before selector or record: even if one object exists, the
            # configured V2 path must never silently fall back to v1.
            publish_fixture(candidate_file, canonical(candidate_policy))
            denied(preflight, worker.RoutingError, "shared image maintenance coordination is unverified")
            publish_fixture(selected, selector)
            denied(preflight, worker.RoutingError, "shared image maintenance coordination is unverified")
            publish_fixture(transition_file, payload)
            proof = preflight()
            for field, bad in (
                ("repository", "newdarwindev/runspindle"), ("run_id", 501),
                ("attempt", 2), ("workflow_id", 601), ("head_sha", "e" * 40), ("id", 43),
            ):
                denied(lambda: preflight(identity | {field: bad}), worker.RoutingError, "job_outside_reviewed_scope")
            denied(lambda: reserve(None), SchemaRejected, "lacks a worker proof")
            denied(lambda: reserve(proof, job=raw_job | {"id": 42}), SchemaRejected, "worker_reservation_drift")
            denied(lambda: reserve(proof, job=raw_job | {"repository": "runspindle"}),
                   SchemaRejected, "job_outside_reviewed_scope")
            denied(lambda: reserve(proof, data=details | {"run_id": 501}), SchemaRejected, "job_outside_reviewed_scope")
            alias = v2 / "image-alias.qcow2"
            alias.symlink_to(image)
            denied(lambda: reserve(proof, data=details | {"image_path": str(alias)}),
                   SchemaRejected, "uses an alias")
            # The independent transaction re-reads the active selector. A
            # missing or stale selector does not consume a worker proof.
            saved = v2 / ".selection-held"
            selected.rename(saved)
            denied(lambda: reserve(proof), SchemaRejected, "transition_evidence_unavailable")
            publish_fixture(selected, selector.replace(b'"epoch":1', b'"epoch":0'))
            denied(lambda: reserve(proof), SchemaRejected, "active_selector_changed")
            selected.unlink()
            different = selector.replace(b'"job_ids":[41,42]', b'"job_ids":[41]')
            publish_fixture(selected, different)
            state.ordinary_custody_transition = TransitionGate(dispatcher, state_source, sha(different))
            denied(lambda: reserve(proof), SchemaRejected, "worker_selector_drift")
            require(preflight().selector_sha256 == sha(different), "different selector did not verify independently")
            selected.unlink()
            saved.rename(selected)
            state.ordinary_custody_transition = gate
            require(not state.all_resources(), "a rejected transaction wrote a row")

            # An explicit v1 restoration must require the original identity;
            # merely removing the transition does not admit the new worker.
            state.ordinary_custody_transition = None
            with patch.object(ImageMaintenance, "production", return_value=maintenance):
                denied(preflight, worker.RoutingError, "dispatcher source is not attested")
                denied(lambda: reserve(proof), SchemaRejected, "proof without protected activation")
                with patch.object(worker, "__file__", str(legacy_worker)):
                    preflight()
            state.ordinary_custody_transition = gate
            row = reserve(proof)
            require(row["details"]["image_reference_v1"]["sha256"] == image_sha and row["slot"] == 0,
                    "reservation did not bind the original image and serial slot")
            second = raw_job | {"id": 42}
            second_proof = preflight(identity | {"id": 42})
            denied(lambda: reserve(second_proof, second), RuntimeError, "Capacity exhausted")
            require(len(state.all_resources()) == 1, "serial or denied transaction changed durable resource count")
            require(qualification.read_bytes() == original and manifest.read_bytes() == original_manifest
                    and policy_path.read_bytes() == original_policy, "legacy protected bytes changed")
        finally:
            state.db.close()
    print(json.dumps({"v2_genuine_worker_gate": True, "v2_genuine_reserve_transaction": True,
                      "cohort_scoped": True, "partial_and_drift_fail_closed": True,
                      "explicit_v1_rollback_accepts_original_only": True,
                      "serial_slot_only": True, "fixture_only": True}))


if __name__ == "__main__":
    main(sys.argv[1])
