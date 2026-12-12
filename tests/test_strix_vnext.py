"""Offline contract tests. No VM, network, enrollment or authority."""
from contextlib import nullcontext
import lzma
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

import yaml

from tools.strix_vnext import canary as c, image as img

OWNER = "0123456789abcdef" * 2


class Recipe(unittest.TestCase):
    def setUp(self):
        self.index = lzma.compress(b"synthetic")
        self.release = (b"Codename: trixie-security\nArchitectures: amd64\n"
                        b"Date: Mon, 30 Nov 2026 10:00:00 UTC\n"
                        b"Valid-Until: Thu, 03 Dec 2026 11:00:00 UTC\nSHA256:\n"
                        + f" {img.sha(self.index)} {len(self.index)} {img.INDEX}\n".encode())

    def test_metadata(self):
        now = 1796126400
        self.assertEqual(img.index_bytes(self.release, "trixie-security", self.index, now), b"synthetic")
        for bad, data, clock in [(self.release, self.index + b"x", now),
                                 (self.release, self.index, now + 9 * 86400),
                                 (self.release, self.index, now - 9 * 86400),
                                 (self.release + b"Codename: trixie\n", self.index, now)]:
            with self.assertRaises(ValueError):
                img.index_bytes(bad, "trixie-security", data, clock)

    def test_unsigned(self):
        with self.assertRaises((subprocess.CalledProcessError, ValueError)):
            img.verify_release(self.release, "trixie-security")

    def test_package(self):
        pin = ("trixie", "example", "1", "pool/example.deb", 3, img.sha(b"abc"), ())
        row = ("Package: example\nArchitecture: amd64\nVersion: 1\nFilename: pool/example.deb\n"
               f"Size: 3\nSHA256: {pin[5]}\n\n").encode()
        img.verify_package(pin, row, b"abc")
        for data, body in ((row * 2, b"abc"), (row, b"abd"), (row.replace(b"amd64", b"arm64"), b"abc")):
            with self.assertRaises(ValueError):
                img.verify_package(pin, data, body)

    def test_busybox_control_epoch(self):
        busybox, = (pin for pin in img.INPUTS if pin[1] == "busybox-static")
        body = b"synthetic BusyBox package"
        # Only size and digest change for this in-memory fixture.
        pin = (*busybox[:4], len(body), img.sha(body), busybox[-1])
        row = ("Package: busybox-static\nSource: busybox (1:1.37.0-6)\n"
               "Version: 1:1.37.0-6+b9\nArchitecture: amd64\n"
               "Filename: pool/main/b/busybox/busybox-static_1.37.0-6+b9_amd64.deb\n"
               f"Size: {len(body)}\nSHA256: {img.sha(body)}\n\n".encode())
        img.verify_package(pin, row, body)
        for old, new in ((b"Version: 1:", b"Version: "),
                         (b"Version: 1:", b"Version: 2:"),
                         (b"busybox-static_1.37", b"busybox-static_1:1.37"),
                         (b"_amd64.deb", b"_arm64.deb")):
            with self.subTest(change=new), self.assertRaisesRegex(ValueError, "wrong package record"):
                img.verify_package(pin, row.replace(old, new), body)

    def test_newc_independent_reader(self):
        raw = img.ramfs(b"fixture")
        self.assertEqual(raw, img.ramfs(b"fixture"))
        self.assertEqual(img.sha(raw), "4d250abaa7fbf4acec7f657137e9652d6d725f14dfe4bf9a131448d18604944d")
        self.assertEqual(subprocess.run(["/usr/bin/cpio", "-it"], input=raw, capture_output=True,
                                        timeout=3, check=True).stdout.splitlines(),
                         b"bin dev proc sys work dev/console bin/busybox init".split())
        self.assertEqual(subprocess.run(["/bin/sh", "-n"], input=img.INIT, timeout=3).returncode, 0)


class Lifecycle(unittest.TestCase):
    def test_absent_admission(self):
        with self.assertRaises(ValueError):
            c.probe(None, None)

    def test_limits(self):
        row = dict(owner=OWNER, image="fixture", custody=True, manager=True, exclusive_slot=True,
                   incumbent_guests=0, private_workspace=True, disk_ok=True, ram_ok=True,
                   network_off=True, bounded_scope=True, memory_max=7 * 1024**3, runtime_max=190)
        c.check_limits(row, OWNER, "fixture")
        for name in row:
            with self.subTest(name=name), self.assertRaises(ValueError):
                c.check_limits(row | {name: 1}, OWNER, "fixture")

    def test_no_devices(self):
        args = c.command(OWNER, 5, 6)
        self.assertEqual(args[args.index("-nic")+1], "none")
        self.assertTrue({"-nodefaults", "-no-user-config", "-no-reboot"} <= set(args))
        self.assertFalse(set(args) & {"-net", "-netdev", "-drive", "-virtfs", "-daemonize"})
        with self.assertRaises(ValueError):
            c.command(OWNER, 5, 5)

    def test_unique_writable_state(self):
        with c.sealed(OWNER, b"fixture") as a, c.sealed("second", b"fixture") as b:
            self.assertNotEqual(os.fstat(a).st_ino, os.fstat(b).st_ino)
            with self.assertRaises(OSError):
                os.write(a, b"change")
        for fd in (a, b):
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_result_binding(self):
        raw = f"STRIX1 {OWNER} {img.sha(('synthetic-v1:' + OWNER).encode())} lo\r\n".encode()
        self.assertEqual(c.readback(OWNER, raw), img.sha(raw))
        for value in (raw * 2, b"", raw.replace(b"lo", b"eth0"), raw.replace(OWNER.encode(), b"other"),
                      raw + bytes(65536)):
            with self.assertRaises(ValueError):
                c.readback(OWNER, value)

    def test_cancel_exact_child_only(self):
        # Two short-lived unrelated non-VM processes. Both are reaped here.
        with subprocess.Popen(["/usr/bin/sleep", "3"]) as other:
            try:
                child = subprocess.Popen(["/usr/bin/sleep", "3"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                with self.assertRaises(TimeoutError), c.owned(child):
                    c.console(child, OWNER, time.monotonic() + 0.025)
                self.assertEqual(child.returncode, -9)
                self.assertTrue(child.stdout.closed)
                self.assertIsNone(other.poll())
            finally:
                other.terminate()

    def test_independent_monitor(self):
        # No guest. This process speaks only a fixed test transcript over anonymous pipes.
        script = """
import json, sys
def emit(value):
    print(json.dumps(value), flush=True)
emit({"QMP": {}})
for name in ("qmp_capabilities", "query-uuid", "cont"):
    if json.loads(input()) != {"execute": name, "id": name}:
        sys.exit(1)
    emit({"return": {"UUID": sys.argv[1]} if name == "query-uuid" else {}, "id": name})
print("fixture serial", file=sys.stderr)
if sys.argv[2] != "missing":
    emit({"event": "SHUTDOWN", "data": {"guest": True, "reason": sys.argv[2]}})
"""
        identity = str(c.uuid.UUID(hex=OWNER))
        for observed, reason in ((identity, "guest-shutdown"), (identity, "guest-reset"),
                                 (identity, "missing"), ("foreign", "guest-shutdown")):
            with self.subTest(observed=observed, reason=reason):
                child = subprocess.Popen([sys.executable, "-IB", "-c", script, observed, reason],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                with c.owned(child):
                    if reason == "guest-shutdown" and observed == identity:
                        self.assertEqual(c.console(child, OWNER, time.monotonic() + 3), b"fixture serial\n")
                    else:
                        with self.assertRaises(ValueError):
                            c.console(child, OWNER, time.monotonic() + 3)
                self.assertIsNotNone(child.returncode)
                self.assertTrue(all(f.closed for f in (child.stdin, child.stdout, child.stderr)))

    def test_nonzero(self):
        child = subprocess.Popen(["/usr/bin/false"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        with self.assertRaises(ValueError), c.owned(child):
            c.console(child, OWNER, time.monotonic() + 2)
        self.assertEqual(child.returncode, 1)

    def test_block_before_spawn(self):
        monitor, lease = Mock(), Mock()
        monitor.reserve_once.return_value = nullcontext(lease)
        monitor.reconciled.return_value = lease.empty.return_value = True
        lease.approved_image.return_value = img.sha(b"approved")
        row = dict(owner=OWNER, image=img.sha(b"approved"), custody=True, manager=True,
                   exclusive_slot=True, incumbent_guests=0, private_workspace=True, disk_ok=True,
                   ram_ok=True, network_off=True, bounded_scope=True, memory_max=c.LIMIT,
                   runtime_max=c.SECONDS + 10)
        with patch.object(c.uuid, "uuid4", return_value=c.uuid.UUID(hex=OWNER)), \
             patch.object(c, "build", return_value=(b"kernel", b"initrd", b"changed")) as build:
            lease.observe.return_value = row | {"incumbent_guests": 1}
            with self.assertRaisesRegex(ValueError, "lease"):
                c.probe(monitor, None)
            build.assert_not_called()
            lease.observe.return_value = row
            with self.assertRaisesRegex(ValueError, "image"):
                c.probe(monitor, None)
            build.return_value = (b"kernel", b"initrd", b"approved")
            lease.observe.side_effect = [row, row | {"manager": False}]
            with self.assertRaisesRegex(ValueError, "lease"):
                c.probe(monitor, None)
        lease.spawn.assert_not_called()
        self.assertEqual(monitor.reconciled.call_count, 3)

    def test_unknown_process_quarantined(self):
        monitor, lease = Mock(), Mock()
        monitor.reserve_once.return_value = nullcontext(lease)
        monitor.reconciled.return_value = False
        lease.empty.return_value = False
        lease.approved_image.return_value = img.sha(b"approved")
        with patch.object(c, "check_limits"), patch.object(c, "owned") as owned, \
             patch.object(c, "build", return_value=(b"kernel", b"initrd", b"approved")):
            with self.assertRaisesRegex(ValueError, "cleanup"):
                c.probe(monitor, None)
            owned.assert_not_called()
        lease.spawn.return_value.kill.assert_not_called()
        monitor.reconciled.assert_called_once()
        for fd in lease.spawn.call_args.kwargs["pass_fds"]:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_failure_reconciliation(self):
        for empty, released in ((True, True), (False, True), (True, False)):
            monitor, lease = Mock(), Mock()
            monitor.reserve_once.return_value = nullcontext(lease)
            monitor.reconciled.return_value = released
            lease.empty.return_value = empty
            with self.assertRaises(RuntimeError if empty and released else ValueError):
                with c.reservation(monitor, OWNER):
                    raise RuntimeError("interrupted")
            lease.empty.assert_called_once_with(OWNER)
            monitor.reconciled.assert_called_once_with(OWNER)


class NativeGraph(unittest.TestCase):
    def test_contract(self):
        path = Path(__file__).resolve().parents[1] / "docs/strix-vnext/core-validation.yml.example"
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        jobs = workflow["jobs"]
        auth = [f"auth_{i}" for i in range(1, 6)]
        parts = "quality component rust mutation_1 mutation_2 mutation_3 mutation_4".split()
        last = "strix-linux-x64"
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(set(jobs), set(auth + parts + [last]))
        self.assertEqual(sum("needs" not in job for job in jobs.values()), 11)
        for name, job in jobs.items():
            self.assertEqual(job["name"], "validation / " + name)
            self.assertEqual(job["runs-on"], ["${{ vars.STRIX_EPHEMERAL_POOL }}"])
            checkout, step = job["steps"]
            self.assertEqual(checkout, {"uses": "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683",
                                        "with": {"persist-credentials": "false"}})
            self.assertNotIn("continue-on-error", job)
            if name != last:
                self.assertEqual(job["outputs"], {"receipt": "${{ steps.check.outputs.receipt }}"})
                self.assertEqual(step["id"], "check")
            if name in parts:
                self.assertEqual(step["run"], f'python3 tools/partition_validation.py {name} --output "$GITHUB_OUTPUT"')
        self.assertEqual(jobs["mutation_2"]["needs"], auth)
        env = jobs["mutation_2"]["steps"][1]["env"]
        self.assertEqual(env["RUNSPINDLE_AUTH_SHARDS"], "1")
        for i, name in enumerate(auth, 1):
            self.assertIn(f"--shard {i})", jobs[name]["steps"][1]["run"])
            self.assertEqual(env[f"RUNSPINDLE_AUTH_SHARD_{i}"], "${{ needs." + name + ".outputs.receipt }}")
        aggregate = jobs[last]
        self.assertEqual(aggregate["needs"], parts)
        self.assertEqual(aggregate["if"], "${{ always() }}")
        self.assertEqual(aggregate["steps"][1]["run"], "python3 tools/partition_validation.py aggregate")
        for name in parts:
            for field, attr in (("RESULT", "result"), ("RECEIPT", "outputs.receipt")):
                self.assertEqual(aggregate["env"][field + "_" + name.upper()],
                                 "${{ needs." + name + "." + attr + " }}")

    def test_pinned_core_projection(self):
        # Derived directly from Core workflow blob 744358f5cf2653f7bb39d38323b9331271967e7d.
        path = Path(__file__).resolve().parents[1] / "docs/strix-vnext/core-validation.yml.example"
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        for key, job in workflow["jobs"].items():
            row = {k: v for k, v in job.items() if k in ("name", "needs", "timeout-minutes", "if", "env")}
            workflow["jobs"][key] = dict(row, checkout=job["steps"][0],
                                         partition_env=job["steps"][1].get("env"),
                                         output=list(job.get("outputs", {})))
        self.assertEqual(img.sha(img.canonical(workflow).rstrip(b"\n")),
                         "b678ae2001322fd5b6051369e2ddc2690d87c74d2ce4a7a9b8160cda9b6f1a13")
