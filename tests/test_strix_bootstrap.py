"""No live manager, production pins, keys, State, selector or writer."""
from contextlib import redirect_stdout
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools.serial_review import bootstrap_inspect as inspect
from tools.serial_review import ordinary_bootstrap as boot

sha, canonical = boot.sha, boot.canonical
UNIT = (f"Id={inspect.UNIT}\nLoadState=loaded\nWorkingDirectory=/scratch\n"
        "ActiveState=inactive\nSubState=dead\nMainPID=0\nControlPID=0\n").encode()


class Bootstrap(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(inspect, "WORKDIR", sha(b"/scratch")))
        self.plan = {name: sha(name.encode()) for name in
                     "unit_definition fence witness_domain ledger record baseline prior_policy next_policy slots projection".split()}
        self.plan.update(source=boot.source_digest(), installer=inspect.INSTALLER, action="stage")
        self.approved = sha(canonical(self.plan))
        self.snap = boot.Snapshot(self.approved, UNIT, self.plan["unit_definition"],
                                  self.plan["fence"], True, sha(b"retained"), 100, 500)

    def sample(self, obj, previous=(0, 0, 0), boot_ns=101, now=500):
        return boot._sample(obj, self.plan, self.approved, now, previous, boot_ns)

    def test_inspect_unit(self):
        self.assertTrue(inspect.decode(UNIT)["stopped"])
        for old, new in ((b"inactive", b"active"), (b"dead", b"running"),
                         (b"MainPID=0", b"MainPID=12"), (b"ControlPID=0", b"ControlPID=2")):
            self.assertFalse(inspect.decode(UNIT.replace(old, new))["stopped"])

    def test_unit_mismatch(self):
        for bad in (UNIT + b"MainPID=0\n", UNIT.replace(b"scratch", b"other"),
                    UNIT.replace(b"loaded", b"masked"), UNIT.replace(b"direct", b"unrelated"), b""):
            with self.assertRaises(ValueError):
                inspect.decode(bad)

    def test_fixed_query(self):
        with patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=UNIT)) as run:
            self.assertTrue(inspect.observe()[0]["stopped"])
            argv = run.call_args.args[0]
            self.assertIn("--user", argv)
            self.assertIn(inspect.UNIT, argv)
            self.assertIn("show", argv)
            self.assertNotIn("ExecStart", " ".join(argv))

    def test_disjoint_failure(self):
        with patch.object(inspect.review.survey, "packet") as packet, redirect_stdout(io.StringIO()):
            self.assertEqual(inspect.main(["stage"]), 2)
            packet.assert_not_called()

    def test_bus_error_and_unstable(self):
        with patch.object(inspect.review.survey, "packet", return_value={}), \
             patch.object(inspect, "PACKET", sha(canonical({}))):
            for result in (subprocess.TimeoutExpired("private", 5),
                           [(dict(stopped=True), "one"), (dict(stopped=True), "two")]):
                with patch.object(inspect, "observe", side_effect=result), redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(inspect.main(["--inspect"]), 2)
                    self.assertFalse(any(json.loads(out.getvalue())[k] for k in ("authority", "apply", "observed")))

    def test_scope(self):
        boot._scope("stage", self.plan, self.approved)
        for key in self.plan:
            with self.assertRaises(ValueError):
                boot._scope("stage", self.plan | {key: sha(b"changed")}, self.approved)
        with self.assertRaises(ValueError):
            boot._scope("cutover", self.plan, self.approved)

    def test_revoked_inhibition(self):
        for delta in (dict(inhibited=1), dict(fence=sha(b"lost")), dict(unit_definition=""),
                      dict(approval=""), dict(witness=""), dict(unit=UNIT.replace(b"dead", b"running"))):
            with self.assertRaises(ValueError):
                self.sample(replace(self.snap, **delta))

    def test_replay_clock(self):
        previous = self.sample(self.snap)
        with self.assertRaises(ValueError):
            self.sample(self.snap, previous)
        for kwargs in (dict(boot_ns=99), dict(boot_ns=2000000101), dict(now=499), dict(now=503),
                       dict(now=True), dict(previous=(1, 501, 499))):
            with self.assertRaises(ValueError):
                self.sample(self.snap, **kwargs)

    def test_mount_propagation(self):
        mount = b"1 2 3:4 / / rw %s - tmpfs tmpfs rw"
        boot._private([mount % b""])
        for tag in (b"shared:2", b"master:3", b"propagate_from:4"):
            with self.assertRaises(ValueError):
                boot._private([mount % tag])

    def test_policy_descriptor(self):
        with tempfile.TemporaryDirectory() as directory:
            old, new = (Path(directory) / name for name in ("prior_policy", "next_policy"))
            for path in (old, new):
                path.write_bytes(path.name.encode())
            with old.open("rb") as prior:
                boot._policy(prior.fileno(), new, self.plan)
                with self.assertRaises(ValueError):
                    boot._policy(prior.fileno(), old, self.plan)
                new.write_bytes(b"drift")
                with self.assertRaises(ValueError):
                    boot._policy(prior.fileno(), new, self.plan)

    def test_witness_and_manager(self):
        g = Mock(_ROOTS=("selector", "witness"))
        g._domain.return_value = self.plan["witness_domain"]
        g._marker.return_value = b"retained"
        state = SimpleNamespace(image_maintenance=object())
        with self.assertRaises(ValueError):
            boot._witness(g, state, self.plan, self.snap.witness)
        g._history.assert_not_called()
        state._serial_owner = (os.getpid(), threading.get_ident(), state.image_maintenance, True)
        boot._witness(g, state, self.plan, self.snap.witness)
        with self.assertRaises(ValueError):
            boot._witness(g, state, self.plan, sha(b"earlier"))
        g._domain.return_value = sha(b"foreign")
        with self.assertRaises(ValueError):
            boot._witness(g, state, self.plan, self.snap.witness)

    def test_missing_signer_slots(self):
        with self.assertRaises(ValueError):
            boot._slots((), self.plan["slots"], None)

    def test_adapter_wiring_without_apply(self):
        from contextlib import nullcontext
        from dataclasses import make_dataclass
        import sys
        state = SimpleNamespace(image_maintenance=object())
        reader_type = make_dataclass("Readers", "approved ledger identity quiescent pin release_pin now".split())
        readers = reader_type(lambda: (boot.check.NEW, boot.check.SUPPORT, "writers", self.plan["record"]),
                              lambda: self.plan["ledger"], lambda: self.plan["witness_domain"],
                              lambda: True, lambda: None, lambda: None, lambda: 500)
        operator = boot.gate.Operator(state, b"", b"", self.plan["baseline"], b"", lambda: None,
                                      lambda: self.plan["fence"], None, None)
        g = SimpleNamespace(Protected=reader_type, protected=nullcontext)
        modules = {"runner_fleet": SimpleNamespace(ordinary_generation=g),
                   "runner_fleet.state": SimpleNamespace(State=type(state))}
        projection = {boot.check.PRIOR: {}, boot.check.SUPPORT: {}}
        self.plan["projection"] = sha(canonical(projection))
        approval = sha(canonical(self.plan))
        expected = dict(candidate_writers="writers")
        sample = replace(self.snap, approval=approval)
        with patch.dict(sys.modules, modules), patch.object(boot, "sys", SimpleNamespace(flags=SimpleNamespace(isolated=True), dont_write_bytecode=True)), \
             patch.object(boot.sys, "dont_write_bytecode", True), patch.object(boot.os, "geteuid", return_value=0), \
             patch.object(boot.check, "sources", return_value=({}, {})), \
             patch.object(boot.check, "pins", return_value=expected), \
             patch.object(inspect, "PACKET", sha(canonical(expected))), \
             patch.object(boot, "_slots"), patch.object(boot, "_namespace"), \
             patch.object(boot.time, "clock_gettime_ns", return_value=101), \
             patch.object(boot.gate, "execute", return_value="boundary") as boundary:
            def call(value):
                return boot.invoke("stage", operator=operator, readers=readers, plan=self.plan,
                    approved=approval, projection=projection, snapshot=lambda: value, live_fd=None, policy_fd=None)
            with self.assertRaises(ValueError):
                call(replace(sample, inhibited=False))
            boundary.assert_not_called()
            self.assertEqual(call(sample), "boundary")
            with self.assertRaises(ValueError):
                boundary.call_args.args[1].fence()
