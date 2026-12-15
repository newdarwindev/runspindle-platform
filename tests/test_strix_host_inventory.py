"""Signed non-fleet QEMU identities never contribute a runner or a memory credit."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from tools import strix_pilot as pilot
from tools.strix_ordinary import (
    host_inventory as host,
    pool_network,
    pool_schedule,
    release as rel,
    supervisor,
    witness,
)


class HostInventory(TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.proc = self.tmp / "proc"
        self.guest = self.proc / "171"
        self.guest.mkdir(parents=True)
        self.uid = os.getuid()
        self.gid = os.getgid()
        self.name = "sdp-left.service"
        self.group = f"/user.slice/user-{self.uid}.slice/user@{self.uid}.service/app.slice/{self.name}"
        self.cg = self.tmp / self.group[1:]
        self.cg.mkdir(parents=True)
        (self.cg / "cgroup.procs").write_text("171\n")
        (self.guest / "comm").write_text("qemu-system-x86\n")
        (self.guest / "status").write_text(
            f"Uid:{(' ' + str(self.uid)) * 4}\nGid:{(' ' + str(self.gid)) * 4}\n"
        )
        (self.guest / "cgroup").write_text("0::" + self.group + "\n")
        exe = self.tmp / "qemu"
        exe.touch()
        (self.guest / "exe").symlink_to(exe)
        self.enterContext(patch.multiple(host, BIN=exe, GROUPS=self.tmp, MEDIA=self.tmp))
        self.media = self.tmp / "left"
        self.media.mkdir()
        files = {}
        argv = [str(exe), "-name", "sdp-left"]
        for leaf in ("root.qcow2", "seed.iso"):
            path = self.media / leaf
            path.touch()
            info = path.stat()
            files[leaf] = [info.st_dev, info.st_ino]
            argv += ["-drive", "file=" + str(path) + ",if=virtio"]
        self.args = ("\0".join(argv) + "\0").encode()
        (self.guest / "cmdline").write_bytes(self.args)
        self.binding = dict(argv=rel.sha(self.args), unit=rel.sha(b"unit"), files=files)
        self.policy = dict(uid=self.uid, gid=self.gid, units={self.name: self.binding}, version=1)
        self.props = dict(
            Id=self.name,
            LoadState="loaded",
            ActiveState="active",
            SubState="running",
            MainPID="171",
            ControlPID="0",
            ControlGroup=self.group,
            NeedDaemonReload="no",
            InvocationID="a" * 32,
        )
        self.unit = self.enterContext(patch.object(host.subprocess, "check_output", side_effect=self.query))

    def query(self, args, **kwargs):
        self.assertEqual(kwargs["user"], self.uid)
        self.assertEqual(kwargs["extra_groups"], ())
        if args[3] == "cat":
            return b"unit"
        return "\n".join(f"{k}={v}" for k, v in self.props.items()).encode()

    def identify(self, process=None):
        return host.identify(self.policy, process or self.guest)

    def test_signed_scope(self):
        units = {
            name: self.binding | dict(files={"root.qcow2": [2, i * 2 + 1], "seed.iso": [2, i * 2 + 2]})
            for i, name in enumerate(sorted(host.UNITS))
        }
        policy = self.policy | dict(units=units, uid=12, gid=13)
        package = dict(
            host_guests=policy, pool={"continuous": True}, runtime={str(host.BIN): rel.sha(b"sys")}
        )
        user = SimpleNamespace(pw_uid=12, pw_gid=13)
        with (
            patch.object(host.pwd, "getpwnam", return_value=user),
            patch.object(rel, "STATE") as state,
            patch.object(rel, "read", return_value=b"sys"),
        ):
            state.stat.return_value.st_uid = 12
            self.assertEqual(host.contract(package), policy)
            units["sdp-right.service"]["files"]["seed.iso"] = units[self.name]["files"]["seed.iso"]
            with self.assertRaisesRegex(ValueError, "media"):
                host.contract(package)
            units["other.service"] = units.pop(self.name)
            with self.assertRaisesRegex(ValueError, "owner"):
                host.contract(package)

    def test_exact_process_and_service(self):
        self.assertEqual(self.identify()[:3], (self.name, "171", "a" * 32))
        for key, value in (
            ("NeedDaemonReload", "yes"),
            ("ControlPID", "3"),
            ("MainPID", "15"),
            ("ActiveState", "activating"),
            ("ControlGroup", "/system.slice/other"),
        ):
            with self.subTest(key=key), patch.dict(self.props, {key: value}), self.assertRaises(ValueError):
                self.identify()
        self.binding["unit"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "unit changed"):
            self.identify()

    def test_rejects_changed_arguments_and_system_slot(self):
        (self.guest / "cmdline").write_bytes(self.args + b"-extra\0")
        with self.assertRaisesRegex(ValueError, "arguments"):
            self.identify()
        (self.guest / "cmdline").write_bytes(self.args)
        (self.guest / "cgroup").write_text("0::/system.slice/runspindle-vm-1.service")
        with self.assertRaisesRegex(ValueError, "cgroup"):
            self.identify()
        self.unit.assert_not_called()

    def test_rejects_additional_pid_and_replaced_executable(self):
        (self.cg / "cgroup.procs").write_text("171\n172\n")
        with self.assertRaisesRegex(ValueError, "other process"):
            self.identify()
        (self.cg / "cgroup.procs").write_text("171\n")
        (self.guest / "exe").unlink()
        (self.guest / "exe").symlink_to(self.tmp / "other")
        with self.assertRaisesRegex(ValueError, "unknown QEMU"):
            self.identify()

    def test_media_is_bound_by_inode(self):
        path = self.media / "seed.iso"
        path.rename(self.media / "old")
        path.touch()
        with self.assertRaisesRegex(ValueError, "media"):
            self.identify()

    def test_only_runtime_classifies_guest_and_never_runner(self):
        for s in range(4):
            (self.tmp / "slots" / str(s)).mkdir(parents=True)
        with patch.multiple(
            witness,
            ROOT=self.tmp,
            marker=Mock(return_value=["a" * 32]),
            absent=Mock(),
            Path=Mock(return_value=self.proc),
            BOOT=Mock(read_text=lambda: "boot"),
        ):
            with self.assertRaisesRegex(ValueError, "guest or runner"):
                witness.idle()
            result = witness.snapshot({}, host_probe=self.identify)
            self.assertEqual((result["host_guest_count"], result["active"]), (1, {}))
            self.assertEqual(self.unit.call_count, 4)
            other = self.proc / "99"
            other.mkdir()
            (other / "comm").write_text("Runner.Listener")
            with self.assertRaisesRegex(ValueError, "guest or runner"):
                witness.snapshot({}, host_probe=self.identify)
            (other / "comm").write_text("qemu-system-x86")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                witness.snapshot({}, host_probe=lambda p: (self.name, p.name, "id"))

    def test_network_start_checks_real_process_media_and_empty_slots(self):
        for slot in range(4):
            (self.tmp / "slots" / str(slot)).mkdir(parents=True)
        package = {"host_guests": self.policy}
        with (
            patch.multiple(
                witness,
                ROOT=self.tmp,
                marker=Mock(return_value=["a" * 32]),
                absent=Mock(),
                Path=Mock(return_value=self.proc),
                BOOT=Mock(read_text=lambda: "boot"),
            ),
            patch.object(host, "contract", return_value=self.policy),
        ):
            view = pool_network.network_idle(package)
            self.assertEqual(view["desktops"][self.name][:3], (self.name, "171", "a" * 32))
            # A separate release without a signed VM inventory stays strict.
            with self.assertRaisesRegex(ValueError, "guest or runner"):
                pool_network.network_idle({})
            with self.assertRaisesRegex(ValueError, "guest or runner"):
                witness.idle()
            payload = self.tmp / "slots/2/seed.iso"
            payload.touch()
            with self.assertRaisesRegex(ValueError, "payload"):
                pool_network.network_idle(package)
            payload.unlink()
            with patch.object(witness, "absent", side_effect=ValueError("active VM")):
                with self.assertRaisesRegex(ValueError, "active VM"):
                    pool_network.network_idle(package)
            with patch.dict(self.props, {"NeedDaemonReload": "yes"}), self.assertRaises(ValueError):
                pool_network.network_idle(package)
            (self.guest / "cmdline").write_bytes(self.args + b"-extra\0")
            with self.assertRaisesRegex(ValueError, "arguments"):
                pool_network.network_idle(package)
            (self.guest / "comm").write_text("Runner.Worker")
            with self.assertRaisesRegex(ValueError, "guest or runner"):
                pool_network.network_idle(package)

    def test_live_probe_has_no_writer_or_receipt_mode(self):
        package = {"host_guests": {}}
        with patch.object(rel, "observe", return_value={"host_guest_count": 0}) as probe:
            rel.live_snapshot(None, "idle")
            probe.assert_called_once_with("idle")
            rel.live_snapshot(package, "peers", "0=" + "a" * 32)
            probe.assert_called_with("runtime", "peers", "0=" + "a" * 32)
            for mode in ("start", "stop", "writers"):
                with self.assertRaises(ValueError):
                    rel.live_snapshot(package, mode)
            self.assertEqual(probe.call_count, 2)

    def test_small_discovery_never_admits_an_oversized_guest(self):
        package = {"host_guests": {}, "pool": {"continuous": True}}
        gib = pilot.GIB
        self.assertEqual(supervisor.discovery_floor(None), 9 * gib)
        self.assertEqual(supervisor.discovery_floor({"pool": package["pool"]}), 9 * gib)
        budget = dict(
            available_memory=supervisor.discovery_floor(package),
            root_free=40 * gib,
            pool_free=140 * gib,
            filesystem_free=150 * gib,
            pool_metadata_percent=5,
        )
        self.assertEqual(budget["available_memory"], 3648 << 20)
        pool_schedule.require_budget(budget, [pool_schedule.COMPACT_LIMIT], 0)
        with self.assertRaises(pilot.CapacityUnavailable):
            pool_schedule.require_budget(budget, [pool_schedule.SMALL_LIMIT], 0)
        with self.assertRaises(pilot.CapacityUnavailable):
            pool_schedule.require_budget(budget, [pool_schedule.CORE_BUILD_LIMIT], 0)
        with self.assertRaises(pilot.CapacityUnavailable):
            pool_schedule.require_budget(budget, [pool_schedule.SMALL_LIMIT] * 2, 0)
