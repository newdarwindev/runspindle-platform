from importlib import import_module
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools import core_successor_runtime_bootstrap as boot
from tools import strix_manager_claim as claim


class ClosedWorkerBootstrap(unittest.TestCase):
    def test_no_root_peer_or_alternate_arg_signature(self):
        source=Path(__file__).resolve().parents[1]/"worker_entry.py"
        for args in ([],["3","3","5"],["inspect","3","4"]):
            r=subprocess.run([sys.executable,"-I","-S","-B",str(source),*args],
                             capture_output=True,timeout=5,text=True)
            self.assertEqual(r.returncode,2)
            self.assertIn("refused",r.stderr)
            self.assertEqual(r.stdout,"")

    def test_code_only_v1_import_and_legacy_gate_never_reused(self):
        prev=sys.meta_path[:]
        before={k for k in sys.modules if k=="runner_fleet" or k.startswith("runner_fleet.")}
        self.assertFalse(before)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"__init__.py").write_text("origin = 'different disk bytes'\n")
            (root/"not_reviewed.py").write_text("raise RuntimeError()\n")
            finder=boot._ExactLegacySources(root,{"__init__.py":b"origin = 'reviewed bytes'\n",
                "custody_transition_gate.py":b"raise RuntimeError()\n","proof.py":b"number=11\n"})
            try:
                sys.meta_path.insert(0,finder)
                p=import_module("runner_fleet")
                self.assertEqual(p.origin,"reviewed bytes")
                self.assertEqual(Path(p.__file__),root/"__init__.py")
                self.assertEqual(import_module("runner_fleet.proof").number,11)
                for leaf in ("not_reviewed","custody_transition_gate"):
                    with self.assertRaises(boot.RuntimeRefused): import_module("runner_fleet."+leaf)
            finally:
                sys.meta_path[:]=prev
                for name in tuple(sys.modules):
                    if name=="runner_fleet" or name.startswith("runner_fleet."):
                        del sys.modules[name]

    def test_missing_runtime_config_cannot_bind(self):
        for data in ({}, {"version":1}, {"version":True,"extra":"not a closure"}):
            with self.assertRaises(boot.RuntimeRefused): boot._config(claim.raw(data))
