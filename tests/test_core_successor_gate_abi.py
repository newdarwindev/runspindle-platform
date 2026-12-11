"""Run the unchanged worker's actual type/namespace admission lookup."""
from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest import TestCase
from unittest.mock import patch

from tools import core_successor_gate_abi as abi
from tools import strix_manager_claim as gate
from tools import strix_pilot as worker


_SOURCE = """from .support import helper
AUTHORITY_GENERATION = 4
AUTHORITY_NAMESPACE = "dispatcher-transition-epoch4"
class TransitionGate:
    def __init__(self):
        self.expected_selector_sha256 = helper()
"""


class GateABITests(TestCase):
    def prepare(self, source=_SOURCE, *, support='def helper(): return "1"*64\n',previous="0"*64):
        home=TemporaryDirectory()
        root=Path(home.name)
        def cleanup():
            root.chmod(0o755)
            home.cleanup()
        self.addCleanup(cleanup)
        files={"support.py": support.encode(), "custody_transition_gate.py": source.encode()}
        for name,content in files.items():
            p=root/name
            p.write_bytes(content)
            p.chmod(0o444)
        root.chmod(0o555)
        raw=gate.raw({"authority_generation":4,"load_order":["support","custody_transition_gate"],
                      "files":{k:sha256(v).hexdigest() for k,v in files.items()}})
        fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,fd)
        meta=root.stat()
        return root,fd,abi.DetachedAbiPins((meta.st_dev,meta.st_ino),sha256(raw).hexdigest(),previous),raw

    def clean_modules(self):
        for name in list(sys.modules):
            if name==abi._ABI or name.startswith(abi._ABI+"."):
                sys.modules.pop(name)

    def test_actual_unchanged_worker_accepts_only_new_loaded_type_by_identity(self):
        _,fd,pins,raw=self.prepare()
        self.addCleanup(self.clean_modules)
        loaded=abi._load(fd,pins,raw,owner=os.getuid(),immutable=False)
        self.assertIs(worker.custody_gate_module(loaded.TransitionGate()),loaded)
        self.assertEqual(loaded.TransitionGate().expected_selector_sha256,"1"*64)
        self.assertEqual(loaded.__name__,"_runspindle_reviewed_custody_v2.custody_transition_gate")
        lookalike=type("TransitionGate",(),{"__module__":loaded.__name__})
        with self.assertRaises(ValueError):
            worker.custody_gate_module(lookalike())

    def test_existing_binding_is_never_replaced(self):
        _,fd,pins,raw=self.prepare()
        for name in (abi._LEGACY_GATE,abi._ABI,abi._ABI+".custody_transition_gate"):
            existing=ModuleType(name)
            with patch.dict(sys.modules,{name:existing}):
                with self.assertRaises(abi.AbiRefused):
                    abi._load(fd,pins,raw,owner=os.getuid(),immutable=False)
                self.assertIs(sys.modules[name],existing)

    def test_older_generation_or_historical_namespace_or_bytes_denied(self):
        for source,previous in (
            (_SOURCE.replace("AUTHORITY_GENERATION = 4","AUTHORITY_GENERATION = 3"),"0"*64),
            (_SOURCE.replace("dispatcher-transition-epoch4","dispatcher-transition-epoch3"),"0"*64),
            (_SOURCE,sha256(_SOURCE.encode()).hexdigest()),
        ):
            _,fd,pins,raw=self.prepare(source,previous=previous)
            with self.assertRaises(abi.AbiRefused):
                abi._load(fd,pins,raw,owner=os.getuid(),immutable=False)
            self.assertNotIn(abi._ABI,sys.modules)

    def test_unknown_relative_import_cannot_fall_back_and_failed_bind_is_cleared(self):
        _,fd,pins,raw=self.prepare(_SOURCE.replace(".support",".unknown"))
        with self.assertRaises(ModuleNotFoundError):
            abi._load(fd,pins,raw,owner=os.getuid(),immutable=False)
        self.assertFalse(any(x==abi._ABI or x.startswith(abi._ABI+".") for x in sys.modules))

    def test_corrupt_transitive_import_rejected_before_any_module_binding(self):
        root,fd,pins,raw=self.prepare()
        support=root/"support.py"
        support.chmod(0o600)
        support.write_text('def helper(): return "2"*64\n')
        support.chmod(0o444)
        with self.assertRaises(ValueError):
            abi._load(fd,pins,raw,owner=os.getuid(),immutable=False)
        self.assertNotIn(abi._ABI,sys.modules)
