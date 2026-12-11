"""Synthetic review contract; no live job identifiers or file reads."""
from dataclasses import replace
from hashlib import sha256
from unittest import TestCase

from tools import core_post_canary_review as m


class ReviewTests(TestCase):
    def setUp(self):
        self.markers = (b"fixture historical claim", b"fixture canary claim")
        self.scope = m.ReviewScope(
            "fixture-owner/fixture-repo", 1001, 2001, 1, "a"*40, "ci/fixture", 3001,
            "b"*40, "c"*64, (501, "component", 601), (502, "excluded"),
            ((503, "canary"), (504, "quality"), (505, "verify")), 602,
            tuple(sha256(raw).hexdigest() for raw in self.markers), 7*1024**3, 1500,
        )
        repo = {"id": 1001, "full_name": self.scope.repository}
        self.run = {
            "id": 2001, "run_attempt": 1, "workflow_id": 3001, "head_sha": "a"*40,
            "head_branch": "ci/fixture", "event": "push", "repository": repo, "head_repository": repo,
        }
        names = {501: "component", 502: "excluded"}
        names.update(self.scope.cohort)
        self.jobs = {
            jid: {"id": jid, "name": name, "run_id": 2001, "run_attempt": 1, "head_sha": "a"*40,
                  "status": "queued", "runner_id": 0, "runner_name": None, "conclusion": None}
            for jid, name in names.items()
        }
        self.jobs[501].update(status="completed", conclusion="success", runner_id=601)
        self.proofs = {}
        self.complete(503, 602)

    def complete(self, jid, runner):
        resource = f"{jid:032x}"
        self.jobs[jid].update(status="completed", conclusion="success",
                              runner_id=runner, runner_name=f"fixture-{runner}")
        job = self.jobs[jid]
        serial = {"identity": [101, jid, 4096], "sha256": "d"*64}
        self.proofs[jid] = m.TeardownEvidence({
            "id": resource, "repository": "fixture-repo", "phase": "destroyed",
            "requested_job": jid, "runner_name": job["runner_name"],
            "details": {
                "run_id": 2001, "workflow_id": 3001, "runner_id": runner,
                "memory_limit_bytes": 7*1024**3, "image_sha256": "c"*64,
                "retention_custody_verified": True, "guest_payload_disposal_complete": True,
                "image_retained_dependencies_v1": [],
                "guest_payload_disposal": {"files": {"serial.log": serial["identity"]},
                                           "serial_sha256": "d"*64},
                "pilot_result": {
                    "resource": resource, "job_name": job["name"], "workflow_blob": "b"*40,
                    "cleanup": "verified", "cleanup_errors": [], "job": dict(job),
                    "cleanup_outcome": {
                        "schema_version": 2, "status": "verified", "logs_and_evidence": "preserved",
                        "steps": {k: "verified" for k in (
                            "guest_stop", "guest_payload_disposal", "runner_registration_removal"
                        )},
                    },
                },
            },
        }, {"resource": resource, "serial": serial})

    def review(self, **changes):
        inputs = {
            "scope": self.scope, "run": self.run, "workflow_blob": "b"*40,
            "jobs": list(self.jobs.values()), "teardowns": self.proofs, "spent_marker_bytes": self.markers,
            "observed_host_guard": self.scope.guard, "host_idle_verified": True,
        }
        return m.review(**(inputs | changes))

    def test_successful_canary_only_yields_the_next_exact_job(self):
        self.assertEqual(self.review(), {
            "schema_version": 1, "kind": "inert-post-canary-review-no-authority",
            "completed_serial_job_ids": (503,), "remaining_serial_job_ids": (504, 505),
            "excluded_deferred_job_id": 502, "next_review_job_id": 504,
        })

    def test_later_pass_advances_without_reopening_deferred_job(self):
        self.complete(504, 603)
        self.assertEqual(self.review()["next_review_job_id"], 505)
        self.complete(505, 604)
        self.assertIsNone(self.review()["next_review_job_id"])
        self.assertEqual(self.review()["excluded_deferred_job_id"], 502)

    def test_refuse_missing_duplicate_unknown_or_mismatched_attempt_rows(self):
        rows = list(self.jobs.values())
        for value in (rows[:-1], rows + rows[-1:], rows + [rows[-1] | {"id": 999}]):
            with self.subTest(ids=[row["id"] for row in value]), self.assertRaises(m.ReviewRefused):
                self.review(jobs=value)
        self.jobs[504]["run_attempt"] = 2
        with self.assertRaises(m.ReviewRefused):
            self.review()

    def test_refuse_failed_running_or_precanary(self):
        for status, result in (("completed", "failure"), ("in_progress", None),
                               ("completed", "cancelled"), ("completed", "timed_out")):
            with self.subTest(status=status, result=result), self.assertRaises(m.ReviewRefused):
                self.jobs[503].update(status=status, conclusion=result)
                self.review()
        self.jobs[503].update(status="queued", runner_id=0, runner_name=None, conclusion=None)
        with self.assertRaises(m.ReviewRefused):
            self.review(teardowns={})

    def test_refuse_hole_in_serial_prefix(self):
        self.complete(505, 604)
        with self.assertRaises(m.ReviewRefused):
            self.review()

    def test_refuse_assignment_or_completion_of_deferred_job(self):
        self.jobs[502].update(runner_id=605, runner_name="fixture-605")
        with self.assertRaises(m.ReviewRefused):
            self.review()
        self.jobs[502].update(status="completed", conclusion="success")
        with self.assertRaises(m.ReviewRefused):
            self.review()

    def test_refuse_missing_or_mismatched_archive(self):
        with self.assertRaises(m.ReviewRefused):
            self.review(teardowns={})
        proof = self.proofs[503]
        self.proofs[503] = replace(proof, sealed_archive={"resource": "f"*32, "serial": None})
        with self.assertRaises(m.ReviewRefused):
            self.review()

    def test_refuse_incomplete_custody_or_wrong_image(self):
        details = self.proofs[503].resource["details"]
        for key, replacement in (("retention_custody_verified", False), ("image_sha256", "f"*64),
                                 ("image_retained_dependencies_v1", ["fixture-retained"])):
            with self.subTest(key=key), self.assertRaises(m.ReviewRefused):
                original = details[key]
                try:
                    details[key] = replacement
                    self.review()
                finally:
                    details[key] = original

    def test_refuse_wrong_canary_or_reused_runner(self):
        self.complete(503, 603)
        with self.assertRaises(m.ReviewRefused):
            self.review()
        self.complete(503, 602)
        self.complete(504, 602)
        with self.assertRaises(m.ReviewRefused):
            self.review()

    def test_refuse_identity_guard_or_spent_marker_drift(self):
        for changes in (
            {"run": self.run | {"head_sha": "f"*40}}, {"workflow_blob": "f"*40},
            {"spent_marker_bytes": self.markers[::-1]}, {"spent_marker_bytes": (b"fixture historical claim",)},
            {"observed_host_guard": self.scope.guard | {"max_parallel": 2}}, {"host_idle_verified": False},
        ):
            with self.subTest(keys=list(changes)), self.assertRaises(m.ReviewRefused):
                self.review(**changes)

    def test_refuse_overlapping_cohort_scope(self):
        with self.assertRaises(m.ReviewRefused):
            replace(self.scope, cohort=self.scope.cohort + (self.scope.deferred,))
