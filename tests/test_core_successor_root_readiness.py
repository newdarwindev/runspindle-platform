import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from tools import core_successor_root_readiness as ready


class ReadinessTests(TestCase):
    def test_closure_from_actual_fds_and_closed_zero_length_exception(self):
        with TemporaryDirectory() as temp:
            p=Path(temp)
            blank=p/"tools/strix_ordinary/__init__.py"
            blank.parent.mkdir(parents=True)
            blank.touch()
            source=p/"entry.py"; source.write_bytes(b"verified scope")
            files={"entry.py":ready.digest(source.read_bytes()),
                   "tools/strix_ordinary/__init__.py":ready.digest(b"")}
            for f in (blank,source):f.chmod(0o444)
            for d in (blank.parent,blank.parent.parent,p): d.chmod(0o555)
            fd=os.open(temp,os.O_RDONLY|os.O_DIRECTORY)
            try:
                ready.check_tree(fd,files,owner=os.getuid(),immutable=False)
                for bad in (files|{"extra.py":"4"*64},files|{"entry.py":"5"*64}):
                    with self.assertRaises(ready.NotReady):
                        ready.check_tree(fd,bad,owner=os.getuid(),immutable=False)
                p.chmod(0o755); (p/"spoof.py").symlink_to(source); p.chmod(0o555)
                with self.assertRaises(ready.NotReady):
                    ready.check_tree(fd,files,owner=os.getuid(),immutable=False)
            finally:
                os.close(fd)
                for d in (p,blank.parent.parent,blank.parent):d.chmod(0o755)

    def test_manifests_require_detached_pins_and_no_unsafe_leaf_paths(self):
        values={"schema_version":1,"files":{"tools/file.py":"1"*64}}
        raw=ready.canonical(values)
        self.assertEqual(ready.manifest(raw,ready.digest(raw)),values["files"])
        with self.assertRaises(ready.NotReady): ready.manifest(raw,"0"*64)
        for item in ("tools/../file.py","__pycache__/entry.py","name.pyc","/tmp/entry.py","tools//entry.py"):
            raw=ready.canonical(values|{"files":{item:"1"*64}})
            with self.assertRaises(ready.NotReady): ready.manifest(raw,ready.digest(raw))

    def test_approval_claim_and_activation_are_not_readiness_config_inputs(self):
        cfg={"version":1,"worker_manifest":"1"*64,"controller_manifest":"2"*64,
             "interpreter":"3"*64,"gh":"4"*64,"archive_checker":"5"*64,
             "image_sha256":"6"*64,"old_markers":["7"*64,"8"*64,"9"*64],
              "worker_uid":123,"worker_gid":124,"worker_groups":[125],
             "native_commands":{verb:"a"*64 for verb in ready.NATIVE_READ_COMMANDS}}
        raw=ready.canonical(cfg)
        self.assertEqual(ready.readiness_config(raw,ready.digest(raw)),cfg)
        for extra in ({"activation":"0"*64},{"approval":"0"*64},{"claim":"x"},
                      {"worker_gid":True},{"old_markers":cfg["old_markers"][:2]},
                      {"worker_groups":[125,126]},{"native_commands":{"sudo":"a"*64}}):
            raw=ready.canonical(cfg|extra)
            with self.assertRaises(ready.NotReady): ready.readiness_config(raw,ready.digest(raw))

    def test_refuse_inherited_paths_python_settings_or_extra_groups(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        ready.require_reviewed_environment(ready.INSPECTION_ENV)
        for extra in ({"PATH":"/tmp/bin"}, {"PYTHONPATH":"/fixture"}, {"BASH_ENV":"/fixture"}):
            with self.assertRaises(ready.NotReady):
                ready.require_reviewed_environment(ready.INSPECTION_ENV|extra)
        with (
            patch.object(ready.pwd,"getpwnam",return_value=SimpleNamespace(pw_uid=123,pw_gid=124)),
            patch.object(ready.grp,"getgrnam",return_value=SimpleNamespace(gr_gid=125)),
        ):
            cfg={"worker_uid":123,"worker_gid":124,"worker_groups":[125]}
            ready.require_existing_identity(cfg)
            with self.assertRaises(ready.NotReady):
                ready.require_existing_identity(cfg|{"worker_groups":[126]})

    def test_cannot_run_live_or_inspect_from_unprotected_script(self):
        path=Path(ready.__file__).resolve()
        for argv in (["launch","1"*64,"2"*64],["inspect-readiness","1"*64,"2"*64],
                     ["inspect-closures","1"*64,"2"*64]):
            result=subprocess.run([sys.executable,"-I","-S","-B",str(path),*argv],
                                  capture_output=True,timeout=5,text=True)
            self.assertEqual(result.returncode,2)
            self.assertEqual(result.stdout,"")
