"""Synthetic fixtures for a private serial preflight compiler."""
from dataclasses import replace
from hashlib import sha256
import json
from unittest import TestCase

from tests import test_core_post_canary_review as fixture
from tools import core_serial_preflight as p
from tools.core_post_canary_review import ReviewRefused


class CompilerTests(TestCase):
    def setUp(self):
        self.previous = fixture.ReviewTests()
        self.previous.setUp()
        self.previous.jobs[504]["name"] = "validation / quality"
        cohort = ((503, "canary"), (504, "validation / quality"),
                  (505, "verify"), *((i, f"fixture-{i}") for i in range(506, 512)))
        for i, label in cohort[3:]:
            self.previous.jobs[i] = self.previous.jobs[505] | {"id": i, "name": label}
        scope = replace(self.previous.scope, cohort=cohort)
        roles = (
            "candidate_successor_issuer", "candidate_successor_launcher", "core_worker",
            "custody_verifier", "host_helper", "route_policy",
        )
        self.source = {key: f"synthetic bytes for {key}".encode() for key in roles}
        self.policy = p.AnchoredPolicy(
            scope=scope, generation=4, previous_generation=3, previous_launcher_sha256="d"*64,
            previous_issuer_sha256="e"*64, storage_identity_sha256="f"*64,
            source_sha256=tuple((k, sha256(v).hexdigest()) for k,v in self.source.items()),
            min_root_bytes=30 << 30, min_fleet_bytes=48 << 30, min_pool_bytes=48 << 30,
            min_memory_bytes=13 << 30,
        )
        self.host = p.ObservedHost(
            observed_at_unix=1000, root_free_bytes=50 << 30, fleet_free_bytes=200 << 30,
            pool_free_bytes=200 << 30, memory_available_bytes=20 << 30, pool_mode="rw",
            pool_metadata_basis_points=400, storage_identity_sha256="f"*64, active_guest_count=0,
            active_reservations=0, uncertain_custody_count=0, manager_lock_free=True,
            custody_lock_free=True, successor_roots_absent=True, observed_guard=scope.guard,
        )

    def compile(self, **changes):
        inputs = dict(
            policy=self.policy, detached_policy_sha256=self.policy.exact_sha256,
            observed_source_bytes=self.source, observed_host=self.host, now_unix=1001,
            run=self.previous.run, workflow_blob="b"*40, jobs=list(self.previous.jobs.values()),
            teardowns=self.previous.proofs, spent_marker_bytes=self.previous.markers,
            github_observed_at_unix=1001,
        )
        return p.compile_review(**(inputs | changes))

    def test_inert_packet_recommends_first_quality_and_preserves_deferred_job(self):
        packet = json.loads(self.compile())
        self.assertEqual(packet["remaining_serial_job_ids"], list(range(504, 512)))
        self.assertEqual(packet["next_review_job_id"], 504)
        self.assertEqual(packet["deferred_job_id"], 502)
        self.assertIs(packet["full_run_green"], False)
        self.assertIs(packet["live_eligible"], False)
        self.assertIs(packet["requires_external_authorization"], True)

    def test_refuse_claim_that_unresolved_deferred_job_is_covered_or_full_run_green(self):
        with self.assertRaises(ReviewRefused):
            self.compile(require_full_run_green=True)
        self.previous.jobs[502]["runner_id"] = 999
        with self.assertRaises(ReviewRefused):
            self.compile()

    def test_refuse_old_epoch_or_reused_launcher_or_issuer(self):
        for changes in (
            {"generation": 3}, {"previous_generation": 2},
            {"previous_launcher_sha256": dict(self.policy.source_sha256)["candidate_successor_launcher"]},
            {"previous_issuer_sha256": dict(self.policy.source_sha256)["candidate_successor_issuer"]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ReviewRefused):
                replace(self.policy, **changes)
        with self.assertRaises(ReviewRefused):
            self.compile(spent_marker_bytes=self.previous.markers[::-1])

    def test_require_pinned_launcher_issuer_and_independent_policy_digest(self):
        with self.assertRaises(ReviewRefused):
            replace(self.policy, source_sha256=self.policy.source_sha256[1:])
        for observed in (
            {k: v for k,v in self.source.items() if k != "candidate_successor_launcher"},
            self.source | {"candidate_successor_issuer": b"unreviewed bytes"},
            self.source | {"host_helper": b""},
        ):
            with self.subTest(observed=list(observed)), self.assertRaises(ReviewRefused):
                self.compile(observed_source_bytes=observed)
        with self.assertRaises(ReviewRefused):
            self.compile(detached_policy_sha256="0"*64)

    def test_guard_every_resource_and_idle_custody_item(self):
        for changes in (
            {"root_free_bytes": (30 << 30)-1}, {"fleet_free_bytes": (48 << 30)-1},
            {"pool_free_bytes": (48 << 30)-1}, {"memory_available_bytes": (13 << 30)-1},
            {"pool_mode": "ro"}, {"pool_metadata_basis_points": 8000},
            {"storage_identity_sha256": "0"*64}, {"manager_lock_free": False},
            {"custody_lock_free": False}, {"successor_roots_absent": False},
            {"active_guest_count": 1}, {"active_reservations": 1}, {"uncertain_custody_count": 1},
            {"observed_guard": self.host.observed_guard | {"runtime_max_seconds": 1501}},
        ):
            with self.subTest(changes=changes), self.assertRaises(ReviewRefused):
                self.compile(observed_host=replace(self.host, **changes))
        with self.assertRaises(ReviewRefused):
            replace(self.policy, min_pool_bytes=1)

    def test_reject_drift_or_stale_independent_inputs(self):
        for changes in (
            {"workflow_blob": "0"*40}, {"run": self.previous.run | {"head_sha": "0"*40}},
            {"github_observed_at_unix": 900}, {"github_observed_at_unix": 1002},
            {"observed_host": replace(self.host, observed_at_unix=900)}, {"teardowns": {}},
        ):
            with self.subTest(changes=list(changes)), self.assertRaises(ReviewRefused):
                self.compile(**changes)
