"""Check the real slot profiles, reservation boundary and concurrent read path."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace as Obj
from unittest import TestCase
from unittest.mock import patch, Mock

from tools import strix_pilot as pilot
from tools.runner_fleet import host_helper
from tools.strix_ordinary import (
    pool_admission,
    pool_quota,
    pool_schedule as schedule,
    pool_stream as stream,
    pool_slots,
)
from tools.strix_ordinary import pool_transition as transition, release as rel
from test_strix_pool import route, CORE, PLATFORM, job, budget
from test_strix_pool_stream import sample

CORE_ROUTE = route("runspindle-core", CORE)
PLATFORM_ROUTE = route("runspindle-platform", PLATFORM)


class CapacityTests(TestCase):
    def test_exact_ceiling_keeps_full_host_reserve_even_after_credit(self):
        limits = [6400 << 20] * 2 + [1856 << 20] * 2
        for charged in (0, 2 << 30, 7 << 30, 11 << 30):
            need = (18560 << 20) - charged
            self.assertEqual(
                schedule.require_budget(budget(available_memory=need), limits, 0, charged), 124 << 30
            )
            with self.assertRaises(pilot.CapacityUnavailable):
                schedule.require_budget(budget(available_memory=need - 1), limits, 0, charged)
        with self.assertRaises(pilot.CapacityUnavailable):
            schedule.require_budget(budget(available_memory=20 << 30), [7168 << 20] * 2 + [2304 << 20] * 2, 0)

    def test_price_four_mixed_jobs_at_the_exact_boundary(self):
        limits = [1856 << 20, 1856 << 20, 1600 << 20, 1600 << 20]
        for charged in (0, 1551 << 20, 4231 << 20):
            amount = (8960 << 20) - charged
            self.assertEqual(
                schedule.require_budget(budget(available_memory=amount), limits, 0, charged), 124 << 30
            )
            with self.assertRaises(pilot.CapacityUnavailable):
                schedule.require_budget(budget(available_memory=amount - 1), limits, 0, charged)
        with self.assertRaises(ValueError):
            schedule.require_budget(budget(), [1408 << 20], 0)

    def test_compact_jobs_and_builds_are_bound_to_the_exact_partition(self):
        self.assertEqual(schedule.continuous_limit(PLATFORM_ROUTE, job("mutation_2"), PLATFORM), 1600 << 20)
        self.assertEqual(schedule.continuous_limit(PLATFORM_ROUTE, job("component"), PLATFORM), 3584 << 20)
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, job("mutation_2"), CORE), 6400 << 20)
        for task in ("component", "mutation_2", "strix-linux-x64"):
            self.assertEqual(schedule.continuous_limit(PLATFORM_ROUTE, job(task), "0" * 40), 7168 << 20)
            self.assertEqual(schedule.continuous_limit(CORE_ROUTE, job(task), PLATFORM), 7168 << 20)
        with self.assertRaises(ValueError):
            pool_slots.plan("d" * 32, 3, PLATFORM_ROUTE, PLATFORM, job("component"))

    def test_sized_core_needs_exact_route_and_name(self):
        heavy = job("auth_4")
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, heavy, CORE), 6400 << 20)
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, heavy, "a" * 40), 7168 << 20)
        self.assertEqual(schedule.continuous_limit(PLATFORM_ROUTE, heavy, CORE), 7168 << 20)
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, job("auth_6"), CORE), 7168 << 20)
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, job("quality"), CORE), 1856 << 20)
        with self.assertRaises(ValueError):
            pool_slots.plan("a" * 32, 3, CORE_ROUTE, CORE, heavy)
        self.assertEqual(
            pool_slots.plan("a" * 32, 0, CORE_ROUTE, CORE, heavy)["layout"][0]["limit"], 6400 << 20
        )

    def test_guest_profiles_preserve_isolation(self):
        self.assertEqual(rel.sha(Path(host_helper.__file__).read_bytes()), transition.HELPER)
        with (
            TemporaryDirectory() as name,
            patch.object(host_helper, "ROOT", Path(name)),
            patch.object(host_helper, "configured_slots", return_value=(0, 1, 2, 3)),
            patch.object(host_helper, "observe", return_value={"ActiveState": "inactive"}),
            patch.object(
                host_helper.pwd,
                "getpwnam",
                return_value=Obj(pw_name="vm", pw_uid=os.getuid(), pw_gid=os.getgid()),
            ),
            patch.object(host_helper.os, "chown"),
            patch.object(host_helper, "run") as run,
        ):
            for slot, prior, new, old, cap, ram in [
                (0, "ordinary", "core-build", "7G", "6400M", "6144"),
                (1, "medium", "build", "4608M", "3584M", "3328"),
                (2, "slim", "small", "2304M", "1856M", "1664"),
                (3, "slim", "compact", "2304M", "1600M", "1408"),
            ]:
                folder = Path(name) / "slots" / str(slot)
                folder.mkdir(parents=True)
                for file in ("disk.qcow2", "seed.iso"):
                    (folder / file).touch()
                host_helper.start(slot, "a" * 32, profile=prior)
                args = run.call_args.args
                self.assertIn("MemoryMax=" + old, args)
                host_helper.start(slot, "a" * 32, profile=new)
                expected = list(args)
                expected[expected.index("MemoryMax=" + old)] = "MemoryMax=" + cap
                expected[expected.index("-m") + 1] = ram
                self.assertEqual(run.call_args.args, tuple(expected))
            with self.assertRaises(RuntimeError):
                host_helper.start(3, "a" * 32, profile="core-build")

    def test_wait_for_enrollment_releases_the_manager(self):
        held = []

        @contextmanager
        def lock():
            held.append(True)
            try:
                yield
            finally:
                held.pop()

        calls = []

        @contextmanager
        def registration(*args, nonblocking):
            self.assertTrue(held and nonblocking)
            calls.append(True)
            if len(calls) == 1:
                raise BlockingIOError()
            yield

        guard = Obj(locked=False, route=CORE_ROUTE, state=Obj(lock=lock), peers=Mock(return_value={}))
        with (
            patch.object(pilot, "repository_registration", registration),
            patch.object(pilot, "verify_owned_runners") as check,
            patch.object(schedule, "pressure"),
            patch.object(pool_admission.time, "sleep", side_effect=lambda _: self.assertFalse(held)),
            ExitStack() as stack,
        ):
            pool_admission.PoolAdmission.acquire(
                guard, stack, "/repos/" + CORE_ROUTE.repository + "/actions/runners"
            )
            self.assertTrue(held and guard.locked)
            self.assertEqual(len(calls), 2)
            check.assert_called_once()
        self.assertFalse(held or guard.locked)

    def test_parallel_reads_are_one_use_and_dynamic_lookups_remain_fresh(self):
        seen = []
        start = threading.Barrier(3)

        def api(method, path):
            self.assertEqual(method, "GET")
            seen.append(path)
            if len(seen) <= 3:
                start.wait(timeout=5)
            return path

        j = job("rust")
        with pool_quota.fresh_reads(api, CORE_ROUTE, j) as read:
            for _ in range(2):
                self.assertEqual(read("GET", "/user"), "/user")
                self.assertEqual(read("GET", "/dynamic"), "/dynamic")
            with self.assertRaises(ValueError):
                read("POST", "/anything")
        self.assertEqual(seen.count("/user"), 2)
        self.assertEqual(seen.count("/dynamic"), 2)
        self.assertEqual(len(seen), 8)
        with pool_quota.fresh_reads(
            lambda *_: (_ for _ in ()).throw(pilot.GitHubUnavailable()), CORE_ROUTE, j
        ) as read:
            with self.assertRaises(pilot.GitHubUnavailable):
                read("GET", "/user")

    def test_lookahead_and_fairness_when_identical_repositories_share_registration(self):
        g = sample()
        g.workers = {i: Obj(route=CORE_ROUTE, limit=1856 << 20) for i in range(4)}
        g.waiting = [(CORE_ROUTE, job("auth_1", k), CORE) for k in range(12)]
        self.assertTrue(g.needs_work())
        g.waiting = [(CORE_ROUTE, job("component"), CORE), (PLATFORM_ROUTE, job("quality", 1), PLATFORM)]
        del g.workers[0]
        self.assertEqual(stream.pick(g.waiting, g.workers, budget(), 0)[0], 1)
        self.assertEqual(stream.pick(g.waiting, {}, budget(), 0)[0], 0)
        g.waiting.append((CORE_ROUTE, job("strix-linux-x64", 3), CORE))
        self.assertEqual(stream.pick(g.waiting, g.workers, budget(), 0)[0], 2)
