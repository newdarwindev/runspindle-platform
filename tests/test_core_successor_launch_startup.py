from pathlib import Path
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

from tools import core_successor_launch_startup as start


class LaunchStartupTests(TestCase):
    def setUp(self):
        self.static={"version":1,"startup_source":"1"*64,"issue_operator_source":"2"*64,
                     "issue_preview_context":"3"*64}
        self.context=start.canonical(self.static); self.context_digest=start.sha(self.context)
        self.p={"kind":"external-exact-core-e4-first-quality-launch-invocation",
                "generation":4,"startup_context_sha256":self.context_digest,"job_id":800,
                "namespace_identity":[11,22],"worker_identity":[11,23],"controller_identity":[11,24]}
        self.p.update({n+"_sha256":f"{i:064x}" for i,n in enumerate(
            "approval escrow activation new_selector old_selector record writer old_receipt rollback inspector".split(),10)})

    def test_distinct_immutable_launch_invocation_and_source_context(self):
        self.assertEqual(start.closure_context(self.context,self.context_digest),self.static)
        a=start.canonical(self.p)
        self.assertEqual(start.invocation(a,start.sha(a),self.context_digest),self.p)
        for drift in ({"kind":"external-exact-issue-only-invocation"},{"generation":3},
                       {"new_selector_sha256":self.p["old_selector_sha256"]},
                       {"worker_identity":[11,False]},{"startup_context_sha256":"f"*64},{"dispatch":True}):
            raw=start.canonical(self.p|drift)
            with self.assertRaises(start.LaunchStartupRefused):
                start.invocation(raw,start.sha(raw),self.context_digest)

    def test_source_inspection_does_not_open_authority_or_launch(self):
        with (patch.object(start,"protected_root"),
              patch.object(start,"bootstrap",return_value=({},dict.fromkeys(range(97)),None)),
              patch.object(start,"launch_exact") as run):
            result=start.main(["launch_once.py","inspect-closures","a"*64,"b"*64])
            self.assertEqual(result["verified_worker_files"],97)
            self.assertFalse(result["execution_authority"])
            self.assertFalse(result["opened_private_authority"])
            run.assert_not_called()

    def test_uninstalled_cli_refuses_both_modes_and_has_no_issue_api(self):
        path=str(Path(start.__file__).resolve())
        for words in (["inspect-closures","a"*64,"b"*64],
                      ["launch-quality","a"*64,"b"*64,"c"*64],
                      ["issue","a"*64,"b"*64,"c"*64]):
            entry=subprocess.run([sys.executable,"-I","-S","-B",path,*words],
                                  capture_output=True,timeout=5)
            self.assertEqual(entry.returncode,2)
            self.assertEqual(entry.stdout,b"")
