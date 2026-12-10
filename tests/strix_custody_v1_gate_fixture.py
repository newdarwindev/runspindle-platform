"""Exercise the two real v1 gates against a disposable Strix fixture.

This test is opt-in and never uses the installed policy, image or ledger.
Run from the draft checkout, with the exact custody-support checkout as the
argument. The real v1 gate must still reject an unattested dispatcher and
alternate image path: the draft v2 model is deliberately not installed here.
"""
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
from tools.runner_fleet.custody_transition import ReviewedSelection, SCOPE, canonical, verify_worker_transition, verify_reservation_transition

SUPPORT_SHA = "ca221100fa41117f9d8e1b98b05acef885b0e7ff"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main(path):
    support = Path(path).resolve(strict=True)
    got = subprocess.check_output(
        ["git", "-C", str(support), "rev-parse", "HEAD"], text=True,
    ).strip()
    require(got == SUPPORT_SHA, "custody support is not the exact fixture base")
    require(not subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(support), "status", "--porcelain"],
        text=True,
    ).strip(), "custody support checkout has overlays")
    sys.path.insert(0, str(support / "tools"))
    from runner_fleet.image_maintenance import (
        EXTERNAL_PARTICIPANTS, LOCK_BYTES_PREFIX, PROTOCOL, VERSION,
        ImageMaintenance, source_fingerprints,
    )
    from runner_fleet.stage_image import (
        PINNED_DONOR_PINS, ReadOnlyStagingLedger, stage_image,
    )
    from runner_fleet.state import SchemaRejected, State

    def d(payload):
        return hashlib.sha256(payload).hexdigest()

    def seal_fixture_only(path, owner, mode):
        info = path.lstat()
        require(info.st_uid == owner and info.st_mode & 0o777 == mode, "fixture mode differs")

    with tempfile.TemporaryDirectory(prefix="core-v1-gates-") as directory:
        root = Path(directory) / "custody"
        root.mkdir(mode=0o700)
        images = root / "images"
        images.mkdir(mode=0o700, parents=True)
        lock = images / ".image-maintenance.lock"
        lock.write_bytes(LOCK_BYTES_PREFIX + b"0123456789abcdef0123456789abcdef\n")
        lock.chmod(0o660)
        st = lock.stat()
        policy = {
            "protocol": PROTOCOL, "version": VERSION, "lock_path": str(lock),
            "lock_identity": {
                "device": st.st_dev, "inode": st.st_ino, "uid": st.st_uid,
                "gid": st.st_gid, "mode": 0o660, "sha256": d(lock.read_bytes()),
            },
            "source_participants": source_fingerprints() | {
                "dispatcher": d(Path(worker.__file__).read_bytes()),
            },
            "external_participants": {name: d(name.encode()) for name in EXTERNAL_PARTICIPANTS},
        }
        policy_path = images / ".image-maintenance.json"
        policy_path.write_text(json.dumps(policy, sort_keys=True))
        policy_path.chmod(0o400)
        maintenance = ImageMaintenance.for_test(root, owner_uid=os.geteuid(), group_gid=os.getegid())
        donor = images / "fixture-donor.qcow2"
        donor.write_bytes(b"deterministic bytes only, never booted")
        donor.chmod(0o444)
        sha = d(donor.read_bytes())
        pins = dict(PINNED_DONOR_PINS) | {"sha256": sha}
        donor_manifest = images / "fixture-donor.json"
        donor_manifest.write_text(json.dumps({"candidate_path": str(donor), **pins}))
        donor_manifest.chmod(0o444)
        state = State(root / "state")
        try:
            state.image_maintenance = maintenance
            with patch.object(maintenance, "seal_file", side_effect=seal_fixture_only):
                image, manifest = stage_image(
                    donor, donor_manifest, state=ReadOnlyStagingLedger(state.directory),
                    maintenance=maintenance, expected_pins=pins, ordinary_generation=True,
                )
            qualification = image.parent / "qualification.json"
            receipt_bytes = qualification.read_bytes()
            manifest_bytes = manifest.read_bytes()
            v1 = json.loads(receipt_bytes)
            previous = {"receipt_sha256": d(receipt_bytes), "dispatcher_sha256": policy["source_participants"]["dispatcher"],
                        "writer_policy_sha256": v1["writer_policy_sha256"]}
            candidate = dict(zip(("dispatcher_sha256", "verifier_sha256", "writer_policy_sha256"),
                                 (d(s) for s in (b"offline candidate", b"offline verifier", b"offline policy")), strict=True))
            preserved = {k: v1[k] for k in ("image_sha256", "image_identity", "manifest_sha256", "manifest_identity",
                                          "directory_identity", "custody_lock", "legacy_boundary")}
            record = {"version": 2, "scope": SCOPE, "epoch": 1, "predecessor": previous,
                      "candidate": candidate, "preserved": preserved}
            payload = canonical(record)
            selection = ReviewedSelection(1, d(payload), d(receipt_bytes), previous["dispatcher_sha256"], **candidate)
            facts = {k: v for k, v in record.items() if k != "version"}
            facts.update({"image_path": f"/var/lib/runspindle-fleet/images/ordinary-generation-v1/sha256-{sha}/sha256-{sha}.qcow2",
                          "serial_slots": 1})
            job = {"id": 42, "run_id": 43, "attempt": 1, "workflow_id": 44, "head_sha": "d" * 40}
            worker_proof = verify_worker_transition(selection, payload, receipt_bytes, facts, job)
            verify_reservation_transition(worker_proof, selection, payload, receipt_bytes, facts, job)
            with patch.object(ImageMaintenance, "production", return_value=maintenance):
                VerifiedImageReceipt._verify_for_test(image, sha, owner_uid=os.geteuid()).check_identity()
                worker.require_root_image_maintenance_coordination(state, image, sha)
                different_worker = root / "different-worker.py"
                different_worker.write_bytes(b"# not the reviewed dispatcher\n")
                with patch.object(worker, "__file__", str(different_worker)):
                    try:
                        worker.require_root_image_maintenance_coordination(state, image, sha)
                    except worker.RoutingError as error:
                        require(str(error.__cause__) == "dispatcher source is not attested", "wrong worker rejection")
                    else:
                        raise RuntimeError("worker accepted an unattested fixture dispatcher")
                worker.require_root_image_maintenance_coordination(state, image, sha)
            alias = images / "alias.qcow2"
            alias.symlink_to(image)
            try:
                state.reserve({"repository": "runspindle-core", "id": 20}, details={
                    "image_path": str(alias), "image_sha256": sha,
                })
            except SchemaRejected as error:
                require("uses an alias" in str(error.__cause__), "wrong reservation rejection")
            else:
                raise RuntimeError("reservation followed an image alias")
            require(not state.all_resources(), "denied path wrote a durable reservation")
            row = state.reserve({"repository": "runspindle-core", "id": 42}, details={
                "image_path": str(image), "image_sha256": sha,
            })
            require(row["details"]["image_reference_v1"]["sha256"] == sha, "wrong durable image reference")
            require(len(state.all_resources()) == 1, "unexpected reservation count")
            require(qualification.read_bytes() == receipt_bytes, "original fixture receipt changed")
            require(manifest.read_bytes() == manifest_bytes, "original fixture manifest changed")
        finally:
            state.db.close()
    print(json.dumps({"real_v1_worker_attested": True, "real_v1_worker_rejects_unattested": True,
                      "real_v1_reservation_accepts_exact": True, "real_v1_reservation_rejects_alias": True,
                      "v1_receipt_unchanged": True, "v2_model_consumed_genuine_fixture_receipt": True, "uses_disposable_fixture_only": True}))


if __name__ == "__main__":
    main(sys.argv[1])
