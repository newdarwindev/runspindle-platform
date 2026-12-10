import hashlib
import json
import unittest
from copy import deepcopy
from dataclasses import replace

from tools.runner_fleet.custody_transition import (
    AdmissionProof, ReviewedSelection, SCOPE, TransitionRejected,
    canonical, verify_reservation_transition, verify_worker_transition,
)


def d(payload):
    return hashlib.sha256(payload).hexdigest()


class TransitionTest(unittest.TestCase):
    def setUp(self):
        self.image_sha = d(b"image")
        self.job = {"id": 11, "run_id": 22, "attempt": 1, "workflow_id": 31, "head_sha": "a" * 40}
        self.legacy = {
            "version": 1, "namespace": "ordinary-generation-v1",
            "image_sha256": self.image_sha, "directory_identity": [1, 2, 0, 3, 0o750],
            "custody_lock": {"device": 1, "inode": 10, "uid": 0, "gid": 3, "mode": 0o660, "sha256": d(b"lock")},
            "writer_policy_sha256": d(b"old approved writer policy"),
            "legacy_boundary": {"count": 22, "created_through": 42.0, "identity_sha256": d(b"historical ids")},
            "image_identity": [1, 3, 0o100440, 0, 3, 1, 40, 50, 70],
            "manifest_identity": [1, 4, 0o100440, 0, 3, 1, 41, 51, 71],
            "manifest_sha256": d(b"unchanged protected manifest"),
        }
        self.raw_legacy = canonical(self.legacy)
        self.predecessor = {
            "receipt_sha256": d(self.raw_legacy),
            "dispatcher_sha256": d(b"old dispatcher"),
            "writer_policy_sha256": self.legacy["writer_policy_sha256"],
        }
        self.candidate = {
            "dispatcher_sha256": d(b"new dispatcher"),
            "verifier_sha256": d(b"new verifier"),
            "writer_policy_sha256": d(b"new reviewed writer policy"),
        }
        self.preserved = {k: self.legacy[k] for k in (
            "image_sha256", "image_identity", "manifest_sha256", "manifest_identity",
            "directory_identity", "custody_lock", "legacy_boundary",
        )}
        self.record = {
            "version": 2, "scope": SCOPE, "epoch": 2,
            "predecessor": self.predecessor, "candidate": self.candidate,
            "preserved": self.preserved,
        }
        self.raw = canonical(self.record)
        self.selection = ReviewedSelection(
            2, d(self.raw), d(self.raw_legacy), self.predecessor["dispatcher_sha256"],
            self.candidate["dispatcher_sha256"], self.candidate["verifier_sha256"],
            self.candidate["writer_policy_sha256"],
        )
        self.obs = deepcopy(self.record)
        del self.obs["version"]
        self.obs.update({
            "image_path": (
                "/var/lib/runspindle-fleet/images/ordinary-generation-v1/"
                f"sha256-{self.image_sha}/sha256-{self.image_sha}.qcow2"
            ),
            "serial_slots": 1,
        })

    def worker(self, selected=None, raw=None, receipt=None, obs=None, job=None):
        return verify_worker_transition(
            self.selection if selected is None else selected, self.raw if raw is None else raw,
            self.raw_legacy if receipt is None else receipt, self.obs if obs is None else obs,
            self.job if job is None else job,
        )

    def test_exact_worker_and_independent_reservation(self):
        proof = self.worker()
        self.assertEqual(proof, verify_reservation_transition(
            proof, self.selection, self.raw, self.raw_legacy, deepcopy(self.obs), deepcopy(self.job),
        ))
        self.assertEqual(self.raw_legacy, canonical(self.legacy))

    def test_independent_reservation_rejects_drift_between_gates(self):
        proof = self.worker()
        for change in ("id", "run_id", "attempt", "workflow_id", "head_sha"):
            with self.subTest(change=change), self.assertRaisesRegex(TransitionRejected, "worker_reservation_drift"):
                job = self.job | {change: 9 if change != "head_sha" else "f" * 40}
                verify_reservation_transition(proof, self.selection, self.raw, self.raw_legacy, self.obs, job)

    def test_worker_proof_cannot_replace_fresh_readback(self):
        proof = self.worker()
        for bad in ("custody_lock", "legacy_boundary", "manifest_sha256", "image_identity"):
            with self.subTest(bad=bad), self.assertRaisesRegex(TransitionRejected, "observed_custody_drift"):
                obs = deepcopy(self.obs)
                del obs["preserved"][bad]
                verify_reservation_transition(proof, self.selection, self.raw, self.raw_legacy, obs, self.job)
        with self.assertRaisesRegex(TransitionRejected, "worker_reservation_drift"):
            verify_reservation_transition(
                AdmissionProof(1, proof.record_sha256, proof.job), self.selection,
                self.raw, self.raw_legacy, self.obs, self.job,
            )

    def test_interrupted_or_missing_publication_does_not_fallback(self):
        for raw in (b"", self.raw[:100], self.raw[:-1], self.raw + b"\n"):
            with self.subTest(raw=raw), self.assertRaises(TransitionRejected):
                self.worker(raw=raw)
            with self.subTest(raw_reapproved=raw), self.assertRaises(TransitionRejected):
                self.worker(selected=replace(self.selection, record_sha256=d(raw)), raw=raw)
        self.assertEqual(self.raw_legacy, canonical(self.legacy))

    def test_valid_shape_but_wrong_root_pins_fail(self):
        for target in self.candidate:
            for stage in ("selector", "active_record"):
                with self.subTest(target=target,stage=stage), self.assertRaisesRegex(TransitionRejected, "candidate_mismatch"):
                    if stage == "selector":
                        self.worker(selected=replace(self.selection, **{target: "1" * 64}))
                    else:
                        raw = canonical(self.record | {"candidate": self.candidate | {target: "1" * 64}})
                        self.worker(selected=replace(self.selection, record_sha256=d(raw)), raw=raw)

    def test_path_alias_or_expanded_slots_fail_even_with_valid_bytes(self):
        for obs in (
            self.obs | {"image_path": "/var/lib/runspindle-fleet/images/old.qcow2"},
            self.obs | {"image_path": self.obs["image_path"].replace("/sha256-", "/../sha256-", 1)},
            self.obs | {"serial_slots": 2},
            self.obs | {"serial_slots": True},
        ):
            with self.subTest(obs=obs), self.assertRaisesRegex(TransitionRejected, "observed_custody_drift"):
                self.worker(obs=obs)

    def test_selector_and_legacy_must_be_independently_pinned(self):
        for raw in (b"", canonical(self.legacy | {"manifest_sha256": "0" * 64})):
            with self.subTest(raw=raw), self.assertRaisesRegex(TransitionRejected, "legacy_receipt_bytes"):
                self.worker(receipt=raw)

    def test_v2_stale_exact_rollback_record_is_rejected_under_current_epoch(self):
        raw = canonical(self.record | {"epoch": 1})
        with self.assertRaisesRegex(TransitionRejected, "transition_epoch_or_scope"):
            self.worker(selected=replace(self.selection, record_sha256=d(raw)), raw=raw)
        # The preserved original remains byte-identical for an explicit v1
        # restoration; this v2 gate never falls back to v1.
        with self.assertRaisesRegex(TransitionRejected, "transition_fields"):
            self.worker(selected=replace(self.selection, record_sha256=d(self.raw_legacy)), raw=self.raw_legacy)
        self.assertEqual(json.loads(self.raw_legacy), self.legacy)

    def test_forged_custody_reference_in_otherwise_exact_record_fails(self):
        for key, changed in (
            ("custody_lock", self.legacy["custody_lock"] | {"inode": 93}),
            ("legacy_boundary", self.legacy["legacy_boundary"] | {"count": 1}),
            ("image_sha256", "e" * 64),
            ("manifest_sha256", "f" * 64),
        ):
            with self.subTest(key=key), self.assertRaisesRegex(TransitionRejected, "protected_input_drift"):
                raw = canonical(self.record | {"preserved": self.preserved | {key: changed}})
                self.worker(selected=replace(self.selection, record_sha256=d(raw)), raw=raw)

    def test_duplicates_and_boolean_identity_fail(self):
        raw = self.raw.replace(b'"epoch":2', b'"epoch":2,"epoch":2')
        with self.assertRaisesRegex(TransitionRejected, "active_record_format"):
            self.worker(selected=replace(self.selection, record_sha256=d(raw)), raw=raw)
        with self.assertRaisesRegex(TransitionRejected, "job_identity"):
            self.worker(job=self.job | {"id": True})


if __name__ == "__main__":
    unittest.main()
