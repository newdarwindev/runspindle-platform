"""Check the real slot profiles, reservation boundary and concurrent read path."""

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace as Obj
from unittest import TestCase
from unittest.mock import patch, Mock

from tools import strix_pilot as pilot
from tools.runner_fleet import backend, host_helper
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


class GuestPagingTests(TestCase):
    def setUp(self):
        self.guard = guard = object.__new__(pool_admission.PoolAdmission)
        guard.job = job("auth_2")
        guard.identity = {"id": guard.job["id"]}
        guard.generation = "b" * 32
        guard.repo = "runspindle-core"
        guard.workflow = CORE
        guard.release_sha = "a" * 64
        guard.slot = 3
        guard.plan = pool_slots.plan("e" * 32, guard.slot, CORE_ROUTE, CORE, guard.job)
        guard.layout_hash = rel.sha(rel.canonical(guard.plan))
        guard.limit = guard.plan["layout"][0]["limit"]
        self.claim = guard.scope()
        self.resource = dict(
            id="a" * 32,
            slot=3,
            requested_job=guard.job["id"],
            repository=guard.repo,
            details=dict(
                memory_limit_bytes=guard.limit,
                direct_batch=None,
                isolated_direct_pilot=True,
                image_sha256=rel.IMAGE,
                serial_claim=self.claim,
            ),
        )

    def test_only_exact_core_guest_gets_fixed_overlay_command(self):
        self.assertEqual(self.claim["guest_swap_mib"], 2048)
        cmd = pool_admission.core_swap_command(self.resource)
        self.assertEqual(cmd[:3], ["/usr/bin/python3", "-IB", "-c"])
        compile(cmd[3], "<guest>", "exec")
        self.assertIn("os.fchmod(stream.fileno(), 0o600)", cmd[3])
        self.assertIn("size = 2048 << 20", cmd[3])
        self.assertIn("4400 << 20", cmd[3])
        self.assertNotIn(self.claim["name"], cmd[3])
        for change in (
            dict(slot=0),
            dict(guest_swap_mib=1024),
            dict(id=1),
            dict(repository="runspindle-platform"),
            dict(workflow="a" * 40),
            dict(name="validation / auth_6"),
            dict(limit=1856 << 20),
        ):
            with self.subTest(change=change), patch.dict(self.claim, change), self.assertRaises(ValueError):
                pool_admission.core_swap_command(self.resource)
        for change in (
            dict(image_sha256="d" * 64),
            dict(direct_batch="other"),
            dict(isolated_direct_pilot=False),
        ):
            with patch.dict(self.resource["details"], change), self.assertRaises(ValueError):
                pool_admission.core_swap_command(self.resource)
        self.guard.limit = schedule.SMALL_LIMIT
        self.assertNotIn("guest_swap_mib", self.guard.scope())

    def test_backend_rejects_paging_before_effects_without_isolated_verified_boot(self):
        machine = backend.Backend(Mock(), preparation_source_sha="e" * 40)
        receipt = Mock(spec=backend.VerifiedImageReceipt, test_only=False, identity=[0] * 8)
        receipt.check_current.return_value = rel.IMAGE
        with (
            patch.object(machine, "directory") as directory,
            patch.object(backend, "digest", return_value=rel.IMAGE),
        ):
            for options in (
                dict(network_mode="verify"),
                dict(image_receipt=receipt),
                dict(prepare=True, network_mode="verify", image_receipt=receipt),
            ):
                with self.assertRaisesRegex(ValueError, "verified disposable"):
                    machine.create(self.resource, **options)
            directory.assert_not_called()

    def test_rust_needs_its_own_disk_and_paging_profile(self):
        guard = self.guard
        guard.route = CORE_ROUTE
        self.assertEqual(guard.disk_plan(), (24, 0))
        guard.job = job("rust")
        guard.limit = schedule.continuous_limit(CORE_ROUTE, guard.job, CORE)
        self.assertEqual(guard.limit, 2944 << 20)
        self.assertEqual(guard.disk_plan(), (26, 2 << 30))
        details = self.resource["details"]
        details.update(serial_claim=guard.scope(), memory_limit_bytes=guard.limit)
        for size in (24, 48):
            with patch.dict(details, guest_disk_gib=size), self.assertRaises(ValueError):
                pool_admission.core_swap_command(self.resource)
        details["guest_disk_gib"] = 26
        self.assertIn("8704 << 20", pool_admission.core_swap_command(self.resource)[3])

    def test_verified_backend_writes_the_exact_seed_and_overlay(self):
        for name, size in (("auth_1", 24), ("rust", 26), ("quality", 24)):
            with self.subTest(name=name), TemporaryDirectory() as tmp:
                root = Path(tmp)
                slot = root / "slots/3"
                slot.mkdir(parents=True)
                machine = backend.Backend(Mock(directory=root))
                machine.image = Mock()
                machine.image.stat.return_value = Obj(st_uid=0, st_mode=0o444)
                machine.image.is_symlink.return_value = False
                receipt = Mock(spec=backend.VerifiedImageReceipt, test_only=False, identity=[0] * 8)
                receipt.check_current.return_value = rel.IMAGE
                self.guard.job = job(name)
                self.guard.limit = schedule.continuous_limit(CORE_ROUTE, self.guard.job, CORE)
                resource = self.resource
                resource["details"].update(
                    serial_claim=self.guard.scope(), memory_limit_bytes=self.guard.limit, guest_disk_gib=size
                )
                directory = machine.directory(resource)

                def execute(args):
                    if args[0] == "ssh-keygen":
                        (directory / "key.pub").write_text("test")
                    elif args[0] == "qemu-img":
                        self.assertEqual(args[-1], f"{size}G")
                        (slot / "disk.qcow2").touch()
                    else:
                        self.assertEqual(args[0], "cloud-localds")
                        (slot / "seed.iso").touch()

                with (
                    patch.object(backend, "ROOT", root),
                    patch.object(backend, "execute", side_effect=execute),
                    patch.object(backend, "image_binding", return_value={}),
                    patch.object(backend, "helper", return_value={"ActiveState": "inactive"}) as helper,
                ):
                    machine.create(resource, network_mode="verify", image_receipt=receipt)
                helper.assert_called_with("start", 3, resource["id"])
                data = json.loads((directory / "user-data").read_text().split("\n", 1)[1])
                commands = [["sysctl", "-w", "net.ipv6.conf.all.disable_ipv6=1"]]
                if name != "quality":
                    commands.append(pool_admission.core_swap_command(resource))
                self.assertEqual(data["runcmd"], commands)
                self.assertEqual(data["users"][0]["sudo"], [])
                self.assertTrue(data["disable_root"])

    def test_check_swap_before_pin_readback_or_enrollment(self):
        machine, pins = Mock(), Mock()
        header = "Filename Type Size Used Priority\n"
        entry = "/var/lib/strix-build.swap file 2097148 0 -2\n"
        with patch.object(pool_admission.admission.SerialAdmission, "guest_readback") as check:
            for value in (
                "",
                header,
                header + entry * 2,
                header + entry.replace("2097148", "512"),
                header + entry.replace("strix-build", "other"),
            ):
                machine.ssh.return_value.stdout = value
                with self.assertRaisesRegex(ValueError, "guest paging"):
                    self.guard.guest_readback(machine, self.resource, pins)
            check.assert_not_called()
            machine.ssh.return_value.stdout = header + entry
            self.assertIs(self.guard.guest_readback(machine, self.resource, pins), check.return_value)
            check.assert_called_once_with(machine, self.resource, pins)
            machine.reset_mock()
            self.guard.limit = schedule.SMALL_LIMIT
            self.guard.guest_readback(machine, self.resource, pins)
            machine.ssh.assert_not_called()
            self.assertEqual(check.call_count, 2)


class CapacityTests(TestCase):
    def test_core_backlog_fills_every_slot_then_refills_only_the_released_slot(self):
        # A queue of auth/mutation jobs used to admit only one 6400 MiB guest.
        # Price every guest, including forks that have not reached QEMU yet.
        ready = [
            (CORE_ROUTE, job(name, i), CORE)
            for i, name in enumerate(("mutation_1", "auth_1", "auth_2", "auth_3", "auth_4"))
        ]
        exact = budget(available_memory=(4 * 2240 + 2048) << 20)
        workers = {}
        for _ in range(4):
            pos, slot, limit = stream.pick(ready, workers, exact, 0)
            self.assertNotIn(slot, workers)
            self.assertEqual(limit, 2240 << 20)
            r, j, blob = ready.pop(pos)
            self.assertEqual(pool_slots.plan("b" * 32, slot, r, blob, j)["layout"][0]["limit"], limit)
            workers[slot] = Obj(route=r, limit=limit)
        self.assertEqual(set(workers), {0, 1, 2, 3})
        self.assertIsNone(stream.pick(ready, workers, exact, 0))
        for released in range(4):
            peers = {s: w for s, w in workers.items() if s != released}
            for credit in (0, 3 * 1850 << 20):
                available = exact["available_memory"] - credit
                self.assertEqual(
                    stream.pick(ready, peers, budget(available_memory=available), credit),
                    (0, released, 2240 << 20),
                )
                self.assertIsNone(stream.pick(ready, peers, budget(available_memory=available - 1), credit))
                for which in ("pool_free", "filesystem_free"):
                    self.assertIsNone(stream.pick(ready, peers, budget(**{which: (124 << 30) - 1}), credit))

    def test_exact_ceiling_keeps_full_host_reserve_even_after_credit(self):
        limits = [7168 << 20] * 2 + [1856 << 20] * 2
        for charged in (0, 2 << 30, 7 << 30, 11 << 30):
            need = (20096 << 20) - charged
            self.assertEqual(
                schedule.require_budget(budget(available_memory=need), limits, 0, charged), 124 << 30
            )
            with self.assertRaises(pilot.CapacityUnavailable):
                schedule.require_budget(budget(available_memory=need - 1), limits, 0, charged)
        with self.assertRaises(pilot.CapacityUnavailable):
            schedule.require_budget(budget(available_memory=20 << 30), [7168 << 20] * 2 + [2304 << 20] * 2, 0)

    def test_price_the_rust_overlay_for_every_pending_and_live_slot(self):
        for count in range(1, 5):
            limits = [2944 << 20] * count + [2240 << 20] * (4 - count)
            disk = (124 + count * 2) << 30
            available = sum(limits) + (2048 << 20)
            exact = budget(available_memory=available, filesystem_free=disk, pool_free=disk)
            self.assertEqual(schedule.require_budget(exact, limits, 0), disk)
            for key in ("available_memory", "filesystem_free", "pool_free"):
                with self.assertRaises(pilot.CapacityUnavailable):
                    schedule.require_budget(exact | {key: exact[key] - 1}, limits, 0)
        self.assertEqual(schedule.require_budget(budget(), [2944 << 20, 1856 << 20], 24 << 30), 122 << 30)
        for slot in range(4):
            peers = {s: Obj(route=CORE_ROUTE, limit=2240 << 20) for s in range(4) if s != slot}
            rust = [(CORE_ROUTE, job("rust"), CORE)]
            self.assertEqual(
                stream.pick(rust, peers, budget(available_memory=11712 << 20), 0), (0, slot, 2944 << 20)
            )
            self.assertIsNone(stream.pick(rust, peers, budget(pool_free=(126 << 30) - 1), 0))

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
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, job("mutation_2"), CORE), 2240 << 20)
        for task in ("component", "mutation_2", "strix-linux-x64"):
            self.assertEqual(schedule.continuous_limit(PLATFORM_ROUTE, job(task), "0" * 40), 7168 << 20)
            self.assertEqual(schedule.continuous_limit(CORE_ROUTE, job(task), PLATFORM), 7168 << 20)
        with self.assertRaises(ValueError):
            pool_slots.plan("d" * 32, 3, PLATFORM_ROUTE, PLATFORM, job("component"))

    def test_sized_core_needs_exact_route_and_name(self):
        heavy = job("auth_4")
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, heavy, CORE), 2240 << 20)
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, heavy, "a" * 40), 7168 << 20)
        self.assertEqual(schedule.continuous_limit(PLATFORM_ROUTE, heavy, CORE), 7168 << 20)
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, job("auth_6"), CORE), 7168 << 20)
        self.assertEqual(schedule.continuous_limit(CORE_ROUTE, job("quality"), CORE), 1856 << 20)
        with self.assertRaises(ValueError):
            pool_slots.plan("a" * 32, 3, CORE_ROUTE, CORE, job("auth_6"))
        for slot in range(4):
            self.assertEqual(
                pool_slots.plan("a" * 32, slot, CORE_ROUTE, CORE, heavy)["layout"][0]["limit"], 2240 << 20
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
                (0, "slim", "core-build", "2304M", "2240M", "2048"),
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
                host_helper.start(3, "a" * 32, profile="build")
            host_helper.start(3, "a" * 32, profile="core-build")
            self.assertIn("MemoryMax=2240M", run.call_args.args)
            expected = list(run.call_args.args)
            expected[expected.index("MemoryMax=2240M")] = "MemoryMax=2944M"
            expected[expected.index("-m") + 1] = "2688"
            expected[expected.index("-smp") + 1] = "4"
            host_helper.start(3, "a" * 32, profile="core-rust")
            self.assertEqual(run.call_args.args, tuple(expected))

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
