"""Continuous occupancy without sharing a guest, route or claim."""

from contextlib import nullcontext
from copy import deepcopy
from threading import Event
from types import SimpleNamespace as Obj
from unittest import TestCase
from unittest.mock import Mock, patch
from tools import strix_pilot as pilot
from tools.strix_ordinary import pool_stream as stream, pool_slots as slots, pool_transition as transition
from tools.strix_ordinary import release as rel, pool_dispatch as dispatch, pool_schedule as schedule
from tools.strix_ordinary import submission as pr
from test_strix_pool import route, ROOT, CORE, PLATFORM, G, budget
from test_strix_pool_refill import sibling

CORE_ROUTE = route("runspindle-core", CORE)
PLATFORM_ROUTE = route("runspindle-platform", PLATFORM)
ROOT_ROUTE = route("runspindle", ROOT)
SLIM = schedule.SMALL_LIMIT


def sample():
    pool = transition.policy("c" * 64, dict(release="a" * 64, trials="b" * 64), continuous=True)
    repos = {
        r.repository: dict(
            workflow_id=r.workflow_id,
            workflows={r.workflow_blob: {"jobs": ["quality", "component", "rust", "strix-linux-x64"]}},
        )
        for r in (CORE_ROUTE, PLATFORM_ROUTE, ROOT_ROUTE)
    }
    package = dict(pool=pool, repos=repos, image=rel.IMAGE, slots=list(range(4)))
    owner = Obj(
        package=package,
        core_done=True,
        tether_done=True,
        stopping=Event(),
        refuse=Mock(),
        ordinary={r.repository: r for r in (CORE_ROUTE, PLATFORM_ROUTE, ROOT_ROUTE)},
        cursor=0,
        held={},
        recheck={},
        routes=[CORE_ROUTE, PLATFORM_ROUTE, ROOT_ROUTE],
        inbox=Obj(heads=[], available=lambda *args: [], next=float("inf")),
        remember=Mock(),
        follow=None,
    )
    state = Mock()
    state.active.return_value = []
    state.lock.return_value = nullcontext()
    state.transaction.return_value = nullcontext()
    group = stream.Stream(owner, state, Mock())
    group.composition = False
    return group


class RegistryTests(TestCase):
    def setUp(self):
        self.g = sample()
        self.j = sibling("quality", 2, 9)
        self.plan = slots.plan(self.g.book.wave, 3, CORE_ROUTE, CORE, self.j)
        self.g.book.publish(self.plan)
        self.digest = rel.sha(rel.canonical(self.plan))
        self.scope = dict(
            repository="runspindle-core",
            name=self.j["name"],
            id=self.j["id"],
            label=self.j["labels"][0],
            head_sha=self.j["head_sha"],
            attempt=1,
            run_id=9,
            workflow=CORE,
            slot=3,
            limit=SLIM,
            workflow_id=CORE_ROUTE.workflow_id,
            layout=self.digest,
            wave=self.g.book.wave,
            release=self.g.digest,
            generation="a" * 32,
        )
        self.d = dict(
            serial_claim=self.scope,
            run_id=9,
            workflow_id=CORE_ROUTE.workflow_id,
            memory_limit_bytes=SLIM,
            direct_batch=None,
            isolated_direct_pilot=True,
            image_sha256=rel.IMAGE,
            runner_id=55,
        )
        self.r = dict(
            slot=3,
            phase="registered",
            id="abc",
            runner_name="runspindle-fleet-abc",
            requested_job=self.j["id"],
            repository="runspindle-core",
            details=self.d,
        )
        self.g.state.active.return_value = [self.r]
        self.g.state.get.return_value = self.scope | dict(reservation=81, resource="abc")
        self.g.state.db.execute.return_value.fetchall.return_value = [(81,)]
        self.g.workers[3] = Obj(route=CORE_ROUTE, job=self.j)

    def test_must_retain_ownership_through_teardown(self):
        self.assertEqual(self.g.owned(), {3: self.r})
        self.assertEqual(self.g.others(CORE_ROUTE, 17), {(self.r["runner_name"], 55)})
        self.assertEqual(self.g.others(PLATFORM_ROUTE, 17), set())
        with self.assertRaises(ValueError):
            self.g.others(CORE_ROUTE, 9)
        with self.assertRaises(ValueError):
            self.g.book.publish(self.plan)
        with self.assertRaises(ValueError):
            self.g.book.clear(self.plan | dict(wave="other"))
        self.g.book.clear(self.plan)
        with self.assertRaises(ValueError):
            self.g.owned()

    def test_refuse_drift_in_cross_repository_peer(self):
        for key, value in (
            ("slot", 1),
            ("wave", "b" * 32),
            ("workflow", PLATFORM),
            ("workflow_id", 42),
            ("head_sha", "1" * 40),
            ("id", 1011),
            ("attempt", 2),
            ("limit", 3 * G),
            ("generation", "d" * 32),
            ("release", "a" * 64),
            ("layout", "0" * 64),
            ("label", "generic"),
            ("repository", "runspindle-platform"),
        ):
            with (
                patch.dict(self.scope, {key: value}),
                self.subTest(key=key),
                self.assertRaises((ValueError, KeyError)),
            ):
                self.g.owned()
        for key, value in (
            ("image_sha256", "d" * 64),
            ("memory_limit_bytes", pilot.MIXED_SLIM_LIMIT),
            ("direct_batch", "other"),
        ):
            with patch.dict(self.d, {key: value}), self.assertRaises(ValueError):
                self.g.owned()
        with patch.dict(self.r, {"phase": "uncertain"}), self.assertRaises(ValueError):
            self.g.owned()
        self.g.state.get.side_effect = [self.g.state.get.return_value, None]
        with self.assertRaises(ValueError):
            self.g.owned()

    def test_job_and_slot_must_match_the_shared_record(self):
        guard = Obj(
            package=self.g.package,
            ordinary=True,
            plan=self.plan,
            slot=3,
            route=CORE_ROUTE,
            job=self.j,
            workflow=CORE,
            layout_hash=self.digest,
        )
        self.g.book.member(guard)
        for delta in [
            dict(slot=1),
            dict(ordinary=False),
            dict(job=sibling("quality", 3, 9)),
            dict(layout_hash="a" * 64),
        ]:
            with self.assertRaises(ValueError):
                self.g.book.member(Obj(**(vars(guard) | delta)))
        with self.assertRaises(ValueError):
            slots.plan(self.g.book.wave, 3, CORE_ROUTE, CORE, sibling("future_build", 1, 9))

    def test_forked_reader_observes_a_later_replacement(self):
        ctx = pilot.get_context("fork")
        pipe, other = ctx.Pipe()

        def watch():
            other.send(self.g.book.read(3).hex())
            if other.poll(3):
                other.recv()
                other.send(self.g.book.read(3).hex())

        worker = ctx.Process(target=watch)
        worker.start()
        try:
            self.assertTrue(pipe.poll(3))
            self.assertEqual(pipe.recv(), self.digest)
            self.g.book.clear(self.plan)
            next_job = slots.plan(self.g.book.wave, 3, PLATFORM_ROUTE, PLATFORM, sibling("quality", 5, 11))
            self.g.book.publish(next_job)
            pipe.send(1)
            self.assertTrue(pipe.poll(3))
            self.assertEqual(pipe.recv(), rel.sha(rel.canonical(next_job)))
        finally:
            worker.join(4)
            pipe.close()
            other.close()
        self.assertEqual(worker.exitcode, 0)

    def test_only_current_verified_tier_can_publish(self):
        with patch.object(rel, "verify", return_value=self.g.package), patch.object(schedule, "pressure"):
            self.g.authorize(PLATFORM_ROUTE, "b" * 40)
            with self.assertRaises(ValueError):
                self.g.authorize(ROOT_ROUTE, "b" * 40)
            self.g.sent.add((PLATFORM_ROUTE.repository, "b" * 40))
            with self.assertRaises(ValueError):
                self.g.authorize(PLATFORM_ROUTE, "b" * 40)
            self.g.owner.stopping.set()
            with self.assertRaises(ValueError):
                self.g.authorize(CORE_ROUTE, "2" * 40)


class SchedulingTests(TestCase):
    def test_fill_a_released_slot_from_another_run_while_three_are_busy(self):
        g = sample()
        items = [sibling("quality", i, 10 + i) for i in range(5)]
        for j in items[:4]:
            g.add(CORE_ROUTE, [j], CORE)
        opened = []

        class Child:
            def __init__(self, target, args):
                self.j = args[2]
                self.live = True
                self.exitcode = 0

            def start(self):
                opened.append(self.j["id"])

            def is_alive(self):
                return self.live

            def join(self):
                pass

        g.ctx = Obj(Process=Child, Barrier=Mock())
        with (
            patch.object(pilot, "github_rate_limit_delay", return_value=0),
            patch.object(
                dispatch, "verify_done", return_value={"limit": SLIM, "release": g.digest, "job": 101}
            ) as verify,
        ):
            for _ in range(4):
                g.launch(stream.pick(g.waiting, g.workers, budget(), 0))
            g.add(PLATFORM_ROUTE, [items[-1]], PLATFORM)
            self.assertIsNone(stream.pick(g.waiting, g.workers, budget(), 0))
            used = g.workers[0]
            used.process.live = False
            g.retire()
            verify.assert_called_once()
            self.assertEqual(set(g.workers), {1, 2, 3})
            self.assertEqual(g.book.read(0), bytes(32))
            g.launch(stream.pick(g.waiting, g.workers, budget(), 0))
            self.assertEqual(g.workers[0].route, PLATFORM_ROUTE)
            self.assertEqual(len(g.workers), 4)
            self.assertEqual(opened, [j["id"] for j in items])
            with self.assertRaises(ValueError):
                g.add(PLATFORM_ROUTE, [items[-1]], PLATFORM)

    def test_mixed_profiles_charge_all_disk_and_pending_memory(self):
        workers = {
            0: Obj(route=PLATFORM_ROUTE, limit=pilot.MIXED_MEDIUM_LIMIT),
            1: Obj(route=CORE_ROUTE, limit=pilot.STANDARD_GUEST_MEMORY_LIMIT),
            2: Obj(route=CORE_ROUTE, limit=SLIM),
        }
        items = [
            (CORE_ROUTE, sibling("future_build", 1, 4), CORE),
            (CORE_ROUTE, sibling("quality", 4, 8), CORE),
        ]
        self.assertIsNone(stream.pick(items, workers, budget(filesystem_free=219 * G), 0))
        self.assertIsNone(stream.pick(items, workers, budget(available_memory=15 * G), 0))
        self.assertEqual((1, 3, SLIM), stream.pick(items, workers, budget(), 2 * G))

    def test_fill_four_before_adding_another_large_guest(self):
        workers = {0: Obj(route=CORE_ROUTE, limit=pilot.STANDARD_GUEST_MEMORY_LIMIT)}
        ready = [(CORE_ROUTE, sibling("future_build", 1, 8), CORE)]
        ready.extend((PLATFORM_ROUTE, sibling("quality", k, k), PLATFORM) for k in (10, 11, 12))
        self.assertEqual((1, 3, SLIM), stream.pick(ready, workers, budget(), 0))
        self.assertEqual((0, 0, pilot.STANDARD_GUEST_MEMORY_LIMIT), stream.pick(ready, {}, budget(), 0))

    def test_fill_four_from_cold_start_then_bound_large_job_bypasses(self):
        ready = [(CORE_ROUTE, sibling("future_build", 1, 8), CORE)]
        ready.extend((PLATFORM_ROUTE, sibling("quality", k, k), PLATFORM) for k in range(10, 14))
        exact = budget(available_memory=9472 << 20)
        self.assertEqual(stream.pick(ready, {}, exact, 0), (1, 3, SLIM))
        self.assertEqual(
            stream.pick(ready, {}, exact, 0, oldest=True), (0, 0, pilot.STANDARD_GUEST_MEMORY_LIMIT)
        )
        workers = {3: Obj(route=PLATFORM_ROUTE, limit=SLIM)}
        partial = budget(available_memory=8000 << 20)
        self.assertIsNone(stream.pick(ready, workers, partial, 1472 << 20, oldest=True))
        self.assertEqual(stream.pick(ready, workers, partial, 1472 << 20), (1, 0, SLIM))
        # If the oldest job cannot run even after a drain, keep taking smaller work.
        self.assertEqual(stream.pick(ready, workers, partial, 0, oldest=True), (1, 0, SLIM))

    def test_startup_lookahead_is_bounded_and_never_publishes(self):
        g = sample()
        g.owner.submit = Mock()
        g.owner.inbox.heads = [
            (CORE_ROUTE, dict(headRefOid="c" * 40, number=21, baseRefOid="d" * 40, autoMergeRequest=None))
        ]
        with patch.object(pilot, "github_rate_limit_delay", return_value=0):
            g.prefetch()
            g.owner.submit.assert_not_called()
            with patch.object(g, "supply", return_value=True) as supply:
                g.prefetch()
                self.assertEqual(supply.call_count, 5)
                self.assertTrue(all(call.kwargs == {"queued_only": True} for call in supply.call_args_list))
                g.owner.stopping.set()
                g.prefetch()
                self.assertEqual(supply.call_count, 5)
        with patch.object(g, "supply") as supply:
            g.owner.stopping.clear()
            with patch.object(pilot, "github_rate_limit_delay", return_value=30):
                g.prefetch()
            supply.assert_not_called()

    def test_failure_does_not_permit_slot_reuse(self):
        g = sample()
        j = sibling("quality", 1, 9)
        spec = slots.plan(g.book.wave, 3, CORE_ROUTE, CORE, j)
        g.book.publish(spec)
        w = stream.Worker(
            Obj(is_alive=lambda: False, exitcode=1, join=Mock()), CORE_ROUTE, j, CORE, spec, SLIM
        )
        g.workers[3] = w
        with patch.object(dispatch, "verify_done", side_effect=ValueError), self.assertRaises(ValueError):
            g.retire()
        self.assertIn(3, g.workers)
        self.assertNotEqual(bytes(32), g.book.read(3))

    def test_terminal_aggregate_waits_for_its_own_workers_only(self):
        g = sample()
        j = sibling("quality", 0, 22)
        g.add(CORE_ROUTE, [j], CORE)
        p = sibling("quality", 3, 55)
        g.add(PLATFORM_ROUTE, [p], PLATFORM)
        g.waiting.clear()
        g.workers[3] = Obj(job=j)
        g.workers[2] = Obj(job=p)
        with patch.object(g, "check") as check:
            self.assertFalse(g.follow())
            del g.workers[3]
            self.assertTrue(g.follow())
            check.assert_called_once_with(CORE_ROUTE, 22, j["head_sha"], 1)
        self.assertEqual(len(g.workers), 1)

    def test_auto_merge_and_other_tiers_are_not_copublished(self):
        g = sample()
        row = dict(headRefOid="e" * 40, number=19, baseRefOid="f" * 40, autoMergeRequest=None)
        g.owner.inbox.heads = [
            (CORE_ROUTE, row | dict(autoMergeRequest={"mergeMethod": "SQUASH"})),
            (ROOT_ROUTE, row),
        ]
        g.owner.submit = Mock()
        self.assertFalse(g.supply())
        g.owner.submit.assert_not_called()
        with patch.object(pr, "intent_for", return_value=dict(auto={}, head="e" * 40)):
            self.assertFalse(stream.shareable(CORE_ROUTE, dict(head_sha="e" * 40)))

    def test_no_second_create_during_delayed_visibility(self):
        g = sample()
        row = dict(headRefOid="e" * 40, number=19, baseRefOid="f" * 40, autoMergeRequest=None)
        g.owner.inbox.heads = [(CORE_ROUTE, row)]
        g.owner.submit = Mock(return_value=None)
        g.owner.published = Mock(return_value={"id": 33})
        self.assertTrue(g.supply())
        self.assertFalse(g.supply())
        with patch.object(stream.time, "monotonic", return_value=1e12), patch.object(g, "check") as check:
            self.assertTrue(g.observe_publication())
            check.assert_called_once_with(CORE_ROUTE, 33, "e" * 40, 1)
        g.owner.submit.assert_called_once()
        self.assertFalse(g.published)

    def test_no_zombie_slots_or_publications_outside_new_policy(self):
        g = sample()
        policy = g.package["pool"]
        pkg = g.package | dict(
            files={"tools/runner_fleet/host_helper.py": transition.HELPER},
            transition=dict(scope=transition.SCOPE, version=3, pool_sha256=rel.sha(rel.canonical(policy))),
        )
        self.assertTrue(transition.authorized(pkg))
        for field, value in (
            ("slots", 5),
            ("ordinary", False),
            ("runs", 7),
            ("version", 1),
            ("compact_mib", 1500),
            ("small_mib", 1600),
            ("build_mib", 3072),
        ):
            changed = deepcopy(pkg)
            changed["pool"]["continuous"][field] = value
            changed["transition"]["pool_sha256"] = rel.sha(rel.canonical(changed["pool"]))
            with self.assertRaises(ValueError):
                transition.authorized(changed)
        with self.assertRaises(ValueError):
            transition.policy("c" * 64, continuous=True)
        g.owner.stopping.set()
        g.add(CORE_ROUTE, [sibling("quality", 0, 22)], CORE)
        g.loop()
        self.assertFalse(g.workers)
