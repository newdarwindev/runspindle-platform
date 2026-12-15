"""Capacity, identity, progression and overlap checks without privileged operations."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

from tools import strix_pilot as pilot
from tools.runner_fleet import custody_transition as prior
from tools.runner_fleet.github_jobs import Route
from tools.strix_ordinary import (
    cohort,
    proof,
    pool_host,
    pool_admission as admission,
    pool_dispatch as dispatch,
    pool_schedule as schedule,
    pool_transition as transition,
    release,
    witness,
)

G = pilot.GIB
IMAGE = "a" * 64
HEAD = "1" * 40
ROOT = "c98c66b84136c2d270406eb9a7ee3efc9bfb3725"
ROOT24 = "3fdb98031ac67eb195cf51673fde2cc4a1d177bf"
PLATFORM = "a51298381a2e33978053017b4124b808c8921f7b"
CORE = "744358f5cf2653f7bb39d38323b9331271967e7d"


def route(repo, workflow):
    name = "newdarwindev/" + repo
    return Route(name, 53, pilot.ORDINARY_IMAGE_WORKFLOWS[name], workflow)


def job(name, n=0):
    return dict(
        name="validation / " + name,
        id=100 + n,
        head_sha=HEAD,
        run_id=5,
        run_attempt=1,
        labels=["runspindle-strix-direct-5-1-" + name],
        status="queued",
        runner_name="",
        runner_id=0,
        conclusion=None,
    )


def budget(**fields):
    return (
        dict(
            available_memory=18 * G,
            root_free=40 * G,
            pool_free=260 * G,
            filesystem_free=250 * G,
            pool_metadata_percent=5,
        )
        | fields
    )


def report(i, **fields):
    return (
        dict(
            slot=i,
            started=10 + i,
            released=31 + i,
            job=12 + i,
            run=19,
            attempt=1,
            sha=HEAD,
            name="part" + str(i),
            runner_id=110 + i,
            resource=str(i),
            generation=i,
            invocation=i + 110,
            reservation=i + 500,
            boot="b",
            wave="w",
            release=IMAGE,
            peak=1325 << 20,
            limit=2304 << 20,
            start_us=100 + i,
            stop_us=300 + i,
            assigned_at=f"2026-01-01T00:00:0{i}Z",
            finished_at=f"2026-01-01T00:00:2{i}Z",
            conclusion="success",
        )
        | fields
    )


class CapacityTests(TestCase):
    def test_core_then_exact_tether_before_other_work(self):
        from types import SimpleNamespace

        tether = route("runspindle-tether", pilot.TETHER_NODE_QUALITY_WORKFLOW)
        other = route("runspindle", ROOT)
        control = SimpleNamespace(
            core_done=False, tether_done=False, package={"tether": {"repo": tether.repository, "head": HEAD}}
        )
        parts = [job("quality", 1), job("component", 2)]
        self.assertFalse(schedule.authorized_trial(control, tether, parts))
        control.core_done = True
        self.assertTrue(schedule.authorized_trial(control, tether, parts))
        self.assertEqual(
            [m >> 20 for j, m in schedule.select(tether, parts, tether.workflow_blob, 2, budget())],
            [4608, 4608],
        )
        self.assertFalse(schedule.authorized_trial(control, tether, [parts[0] | {"run_attempt": 2}]))
        self.assertFalse(schedule.authorized_trial(control, tether, [parts[0] | {"head_sha": "0" * 40}]))
        self.assertFalse(schedule.authorized_trial(control, other, parts))
        control.tether_done = True
        self.assertTrue(schedule.authorized_trial(control, other, parts))

    def test_trial_picks_a_wide_set_without_counting_the_aggregate(self):
        cfg = {
            "workflows": {ROOT: {"jobs": ["quality", "component", "mutation_1", "rust", "strix-linux-x64"]}}
        }
        self.assertTrue(schedule.fits_trial(route("runspindle", ROOT), cfg, 4))
        cfg["workflows"][ROOT]["jobs"].remove("rust")
        self.assertFalse(schedule.fits_trial(route("runspindle", ROOT), cfg, 4))
        self.assertTrue(schedule.fits_trial(route("runspindle", ROOT), cfg, 3))

    def test_explicit_root_and_checkout_revision_profiles(self):
        for blob in (ROOT, ROOT24):
            jobs = [job(n, i) for i, n in enumerate(("quality", "component", "rust", "mutation_1"))]
            result = schedule.select(route("runspindle", blob), jobs, blob, 4, budget())
            self.assertEqual([m >> 20 for j, m in result], [3072, 2304, 2304, 2304])
            self.assertEqual([j["id"] for j, m in result], [102, 100, 101, 103])
            for count in (2, 3):
                self.assertEqual(
                    len(schedule.select(route("runspindle", blob), jobs, blob, count, budget())), count
                )

    def test_same_named_job_does_not_inherit_smaller_guest(self):
        for repo, blob in (("runspindle-core", CORE), ("runspindle", "e" * 40)):
            selected = schedule.select(route(repo, blob), [job("rust")], blob, 4, budget())
            self.assertEqual(selected[0][1], 7 * G)

    def test_fourth_slot_demands_measured_profile(self):
        jobs = [job("auth_" + str(i + 1), i) for i in range(5)]
        result = schedule.select(
            route("runspindle-core", CORE), jobs, CORE, 4, budget(available_memory=31 * G)
        )
        self.assertEqual([m for j, m in result], [7 * G, 7 * G, 7 * G])
        self.assertEqual(len(schedule.select(route("runspindle-core", CORE), jobs, CORE, 4, budget())), 2)
        jobs.insert(2, job("quality", 7))
        self.assertEqual(len(schedule.select(route("runspindle-core", CORE), jobs, CORE, 4, budget())), 2)
        minimum = 16 * G + (2304 << 20)
        self.assertEqual(
            len(
                schedule.select(
                    route("runspindle-core", CORE), jobs, CORE, 4, budget(available_memory=minimum)
                )
            ),
            3,
        )

    def test_charge_all_platform_overlays_against_both_limits(self):
        jobs = [job(n, i) for i, n in enumerate(("quality", "component", "mutation_1", "mutation_2"))]
        for prop in ("pool_free", "filesystem_free"):
            chosen = schedule.select(
                route("runspindle-platform", PLATFORM), jobs, PLATFORM, 4, budget(**{prop: 220 * G})
            )
            self.assertEqual([m >> 20 for j, m in chosen], [4608, 2304, 2304, 2304])
            chosen = schedule.select(
                route("runspindle-platform", PLATFORM), jobs, PLATFORM, 4, budget(**{prop: 220 * G - 1})
            )
            self.assertEqual(len(chosen), 3)

    def test_no_admission_below_reserves(self):
        for change in (
            dict(root_free=30 * G - 1),
            dict(available_memory=9 * G - 1),
            dict(pool_metadata_percent=80),
            dict(filesystem_free=49 * G - 1),
            dict(pool_free=49 * G - 1),
        ):
            with self.assertRaises(pilot.CapacityUnavailable):
                schedule.require_budget(budget(**change), [7 * G], 0)

    def test_resident_bytes_only_once(self):
        self.assertEqual(
            schedule.require_budget(budget(available_memory=12 * G), [7 * G, 7 * G], 0, 4 * G), 74 * G
        )
        with self.assertRaises(pilot.CapacityUnavailable):
            schedule.require_budget(budget(available_memory=12 * G - 1), [7 * G, 7 * G], 0, 4 * G)
        with self.assertRaises(ValueError):
            schedule.require_budget(budget(), [7 * G], 0, 8 * G)

    def test_capacity_downshift_preserves_oldest(self):
        jobs = [job("auth_1"), job("quality", 1), job("component", 2)]
        with self.assertRaises(pilot.CapacityUnavailable):
            schedule.select(route("runspindle-core", CORE), jobs, CORE, 4, budget(available_memory=8 * G))
        choice = schedule.select(
            route("runspindle-core", CORE), jobs, CORE, 4, budget(available_memory=10 * G)
        )
        self.assertEqual(choice, [(jobs[0], 7 * G)])

    def test_host_pressure_defers(self):
        with patch("pathlib.Path.read_text", return_value="some avg10=1.00\nfull avg10=0.50"):
            with self.assertRaises(pilot.CapacityUnavailable):
                schedule.pressure()

    def test_unauthorized_topology_rejected(self):
        for slots in ([1], [0, 1], [0, 1, 2, 3], []):
            with self.assertRaises(ValueError):
                transition.authorized(dict(slots=slots))
        with self.assertRaises(ValueError):
            schedule.select(route("runspindle", ROOT), [job("quality")], ROOT, 5, budget())


class EvidenceTests(TestCase):
    def test_four_concurrent_jobs_different_slots(self):
        rows = [report(i) for i in range(4)]
        trial = schedule.overlap(rows, 4, IMAGE)
        self.assertEqual(trial["job_seconds"], 17)
        self.assertEqual(trial["vm_us"], 197)
        with self.assertRaises(ValueError):
            proof.serial_order(rows)

    def test_overlap_rejects_partial_execution_or_drift(self):
        for change in (
            dict(slot=0),
            dict(peak=0),
            dict(peak=2304 << 20),
            dict(conclusion="failure"),
            dict(boot="c"),
            dict(release="a"),
            dict(wave="other"),
            dict(run=21),
            dict(attempt=2),
            dict(start_us=300),
            dict(assigned_at="2026-01-01T00:00:20Z"),
            dict(invocation=110),
            dict(generation=0),
            dict(resource="0"),
            dict(runner_id=110),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                schedule.overlap([report(0), report(1, **change)], 2, IMAGE)

    def test_level_requires_each_previous_trial(self):
        state = Mock()
        recorded = {}
        state.get.side_effect = recorded.get
        package = {"pool": {}}
        digest = release.sha(release.canonical(package))
        with patch.object(schedule, "bound_serial"), patch.object(schedule, "confirm") as confirm:
            self.assertEqual(schedule.ceiling(state, package), 2)
            recorded[schedule.key(digest, 3)] = {"evidence": "later"}
            self.assertEqual(schedule.ceiling(state, package), 2)
            confirm.assert_not_called()
            recorded[schedule.key(digest, 2)] = {"evidence": "prior"}
            self.assertEqual(schedule.ceiling(state, package), 4)
            self.assertEqual(confirm.call_count, 2)
            confirm.side_effect = ValueError
            with self.assertRaises(ValueError):
                schedule.ceiling(state, package)

    def test_failed_sibling_does_not_advance(self):
        bad = [report(0), report(1, conclusion="failure")]
        with self.assertRaises(ValueError):
            schedule.overlap(bad, 2, IMAGE)

    def test_new_admission_cannot_change_peer_assignment(self):
        graph = ["quality", "component", "strix-linux-x64"]
        peer = dict(
            id="c" * 32,
            runner_name="runspindle-fleet-" + "c" * 32,
            details=dict(runner_id=5, serial_claim=dict(label=job("quality")["labels"][0])),
        )
        sending = job("quality") | dict(status="in_progress", runner_id=5, runner_name=peer["runner_name"])
        roster = dict(quality=sending, component=job("component", 1))
        self.assertEqual(cohort.candidates(graph, roster, peers={100: peer}), [roster["component"]])
        for item in ({"runner_id": 4}, {"runner_name": "elsewhere"}, {"labels": ["self-hosted"]}):
            with self.assertRaises(ValueError):
                cohort.candidates(graph, roster | dict(quality=sending | item), peers={100: peer})
        with self.assertRaises(ValueError):
            cohort.candidates(graph, roster)

    def test_assigned_job_cannot_be_a_queued_peer(self):
        with self.assertRaises(ValueError):
            cohort.candidates(
                ["quality", "strix-linux-x64"],
                {"quality": job("quality") | {"runner_id": 9}},
                peers={100: {}},
            )

    def test_missing_witness_or_other_job_cannot_release(self):
        package = {"pins": {}}
        expected = job("quality")
        live = expected | dict(id=111, conclusion="success")
        with patch.object(pilot, "api", return_value=live), patch.object(proof, "teardown") as verify:
            with self.assertRaises(ValueError):
                dispatch.verify_done(package, route("runspindle", ROOT), expected, ROOT, 0, {}, 0)
            verify.assert_not_called()

    def test_unregistered_external_worker_cannot_be_a_peer(self):
        g = object.__new__(admission.PoolAdmission)
        g.book = None
        g.state = Mock()
        g.plan = dict(layout=[])
        g.state.active.return_value = [dict(slot=2, details=dict(serial_claim={}))]
        with self.assertRaises(ValueError):
            g.peers()

    def test_wrong_guest_profile_or_slot_refused(self):
        def example(s, m):
            claim = dict(id=100, slot=s, release=IMAGE, limit=m)
            return dict(
                id="a",
                runner_name="runspindle-fleet-a",
                slot=s,
                requested_job=100,
                details=dict(
                    serial_claim=claim, isolated_direct_pilot=True, direct_batch=None, memory_limit_bytes=m
                ),
            )

        self.assertEqual(pool_host.profile(example(3, 2304 << 20), 3, "a", IMAGE), "slim")
        for row in (example(3, 7 * G), example(2, 2304 << 20), example(3, 3 * G - 1)):
            with self.assertRaises(ValueError):
                pool_host.profile(row, 3, "a", IMAGE)
        with self.assertRaises(ValueError):
            pool_host.profile(example(3, 3 * G), 3, "a", "b" * 64)

    def test_cannot_create_a_slot_outside_the_verified_network(self):
        with self.assertRaises(ValueError):
            witness.observe("start", "a" * 32, "b" * 32, "11", "1", "3", "4", slot=4)

    def test_host_refuses_network_mutation(self):
        with patch.object(admission.subprocess, "check_output") as command:
            with self.assertRaises(ValueError):
                admission.host("network")
            command.assert_not_called()


class ScopeTests(TestCase):
    def setUp(self):
        legacy = dict(
            version=1,
            namespace="ordinary-generation-v1",
            image_sha256=IMAGE,
            directory_identity=[1, 2, 0, 3, 0o750],
            custody_lock=dict(device=1, inode=10, uid=0, gid=3, mode=0o660, sha256=IMAGE),
            writer_policy_sha256="c" * 64,
            legacy_boundary=dict(count=10, created_through=3.0, identity_sha256=IMAGE),
            image_identity=[1] * 9,
            manifest_identity=[2] * 9,
            manifest_sha256="e" * 64,
        )
        raw = release.canonical(legacy)
        pool = transition.policy(IMAGE)
        policy = dict(
            version=3,
            scope=transition.SCOPE,
            epoch=3,
            pool_sha256=release.sha(release.canonical(pool)),
            predecessor=dict(
                receipt_sha256=release.sha(raw),
                dispatcher_sha256="d" * 64,
                writer_policy_sha256=legacy["writer_policy_sha256"],
            ),
            candidate=dict(dispatcher_sha256="f" * 64, verifier_sha256=IMAGE, writer_policy_sha256="e" * 64),
            preserved={k: legacy[k] for k in transition.PRESERVED},
        )
        record = release.canonical(policy)
        sel = prior.ReviewedSelection(
            3, release.sha(record), release.sha(raw), "d" * 64, "f" * 64, IMAGE, "e" * 64
        )
        obs = dict(policy)
        del obs["version"], obs["pool_sha256"]
        obs.update(
            pool=pool,
            image_path=f"/var/lib/runspindle-fleet/images/ordinary-generation-v1/sha256-{IMAGE}/sha256-{IMAGE}.qcow2",
        )
        job = dict(id=1, run_id=10, attempt=1, workflow_id=11, head_sha=HEAD)
        self.args = (sel, record, raw, obs, job)
        self.package = dict(
            pool=pool,
            slots=[0, 1, 2, 3],
            files={"tools/runner_fleet/host_helper.py": transition.HELPER},
            transition=policy,
        )

    def test_worker_and_transaction_require_v3(self):
        proof = transition.verify_worker_transition(*self.args)
        self.assertEqual(transition.verify_reservation_transition(proof, *self.args), proof)
        self.assertTrue(transition.authorized(self.package))
        with self.assertRaises(ValueError):
            prior.verify_worker_transition(*self.args)

    def test_no_degraded_old_scope_or_unsigned_fifth_slot(self):
        sel, data, raw, obs, j = self.args
        for change in (
            dict(maximum=5),
            dict(increase=2),
            dict(trial=4),
            dict(helper="a" * 64),
            dict(qualified=None),
            dict(host_reserve_mib=500),
        ):
            modified = obs["pool"] | change
            with self.assertRaises(ValueError):
                transition.verify_worker_transition(sel, data, raw, obs | {"pool": modified}, j)
            with self.assertRaises(ValueError):
                transition.authorized(self.package | dict(pool=modified))

    def test_changed_release_and_changed_job_refused_in_transaction(self):
        sel, data, raw, obs, j = self.args
        proof = transition.verify_worker_transition(*self.args)
        with self.assertRaises(ValueError):
            transition.verify_reservation_transition(proof, replace(sel, epoch=4), data, raw, obs, j)
        with self.assertRaises(ValueError):
            transition.verify_reservation_transition(proof, sel, data, raw, obs, j | dict(id=2))
