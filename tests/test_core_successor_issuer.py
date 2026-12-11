"""Test detached issue-only policy and real no-replace receipt without root."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import os

from tools import core_successor_issuer as issuer


class IssueEscrowTests(TestCase):
    def setUp(self):
        self.source = {name: f"fixture source {name}".encode() for name in (
            "launcher.py", "worker.py", "custody.py", "host_helper.py", "issuer.py", "route.json"
        )}
        self.scope = {"repository": "fixture/owner", "run_id": 177, "attempt": 1, "head_sha": "a"*40,
                      "workflow_blob": "b"*40, "image_sha256": "c"*64}
        self.policy = {
            "generation": 4, "previous_generation": 3, "job_id": 800, "job_name": "validation / quality",
            "source_sha256": {name: issuer._sha(data) for name,data in self.source.items()},
            "previous_launcher_sha256": "d"*64, "previous_issuer_sha256": "e"*64,
            "issuer_sha256": issuer._sha(self.source["issuer.py"]), "preflight_policy_sha256": "f"*64,
            "scope": self.scope, "expected_e3_marker_sha256": "1"*64, "current_e3_marker_sha256": "1"*64,
        }
        self.preflight = {
            "schema_version": 1, "kind": "private-core-serial-preflight-no-authority",
            "requires_external_authorization": True, "live_eligible": False, "full_run_green": False,
            "deferred_job_unresolved": True, "generation": 4, "detached_policy_sha256": "f"*64,
            "read_only_snapshot_unix": 1001, "github_snapshot_unix": 1001,
            "scope": self.scope, "next_review_job_id": 800,
            "remaining_serial_job_ids": list(range(800, 808)), "deferred_job_id": 799,
        }

    def packet(self, *, approval=None, policy=None, preflight=None):
        policy = self.policy if policy is None else policy
        preflight = self.preflight if preflight is None else preflight
        pr, fr = issuer._canonical(policy), issuer._canonical(preflight)
        a = {
            "kind": "external-core-successor-issue-only", "generation": 4, "job_id": 800,
            "policy_sha256": issuer._sha(pr), "preflight_sha256": issuer._sha(fr),
            "launcher_sha256": policy["source_sha256"]["launcher.py"], "issuer_sha256": policy["issuer_sha256"],
        }
        ar = issuer._canonical(a if approval is None else a | approval)
        return issuer.ExternalIssuePins(1, 2, 3, 4, 800, issuer._sha(ar), issuer._sha(pr), issuer._sha(fr)), pr, ar, fr

    def test_issue_escrow_has_no_launch_authority_and_is_no_replace(self):
        result = issuer._review(*self.packet(), self.source)
        self.assertIs(result["execution_authority"], False)
        self.assertEqual(result["job_id"], 800)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                opts = {"uid": os.getuid(), "device": root.stat().st_dev}
                receipt = issuer._publish(fd, "issued-800.json", result, **opts)
                self.assertEqual(receipt, issuer._sha(issuer._canonical(result)))
                with self.assertRaises(FileExistsError):
                    issuer._publish(fd, "issued-800.json", result | {"execution_authority": True}, **opts)
                self.assertEqual(issuer._read_file(fd, "issued-800.json", immutable=False, **opts),
                                 issuer._canonical(result))
            finally:
                os.close(fd)

    def test_denied_unregistered_privileged_root_path(self):
        with self.assertRaises(issuer.IssuanceRefused):
            issuer.issue_reviewed_release(-1, self.packet()[0], None, now_unix=1001)

    def test_detached_authorization_cannot_be_replaced_by_public_preflight(self):
        pins, policy, approval, preflight = self.packet()
        for alternative in (b"{}", preflight):
            with self.assertRaises(issuer.IssuanceRefused):
                issuer._review(pins, policy, alternative, preflight, self.source)
        with self.assertRaises(issuer.IssuanceRefused):
            issuer._review(*self.packet(approval={"kind": "launch"}), self.source)
        with self.assertRaises(issuer.IssuanceRefused):
            issuer._review(replace(pins, approval_sha256="9"*64), policy, approval, preflight, self.source)

    def test_refuse_launcher_import_change_issuer_replay_or_quality_drift(self):
        changes = (
            {"previous_launcher_sha256": self.policy["source_sha256"]["launcher.py"]},
            {"previous_issuer_sha256": self.policy["issuer_sha256"]},
            {"current_e3_marker_sha256": "2"*64}, {"job_name": "validation / mutation"},
        )
        for change in changes:
            with self.subTest(change=change), self.assertRaises(issuer.IssuanceRefused):
                issuer._review(*self.packet(policy=self.policy | change), self.source)
        for name in self.source:
            with self.subTest(name=name), self.assertRaises(issuer.IssuanceRefused):
                issuer._review(*self.packet(), self.source | {name: b"unreviewed replacement"})
        with self.assertRaises(issuer.IssuanceRefused):
            issuer._review(*self.packet(), {k: v for k,v in self.source.items() if k != "launcher.py"})

    def test_refuse_deferred_or_unreviewed_exact_observation(self):
        for change in (
            {"deferred_job_id": 801}, {"next_review_job_id": 801},
            {"scope": self.scope | {"head_sha": "0"*40}}, {"live_eligible": True}, {"full_run_green": True},
        ):
            with self.subTest(change=change), self.assertRaises(issuer.IssuanceRefused):
                issuer._review(*self.packet(preflight=self.preflight | change), self.source)

    def test_pinned_read_refuses_symlink_or_non_owner_read_only_mode(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "source"
            raw.write_bytes(b"fixture bytes")
            (root / "alias").symlink_to(raw)
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                opts = {"uid": os.getuid(), "device": root.stat().st_dev, "immutable": False}
                with self.assertRaises(OSError):
                    issuer._read_file(fd, "alias", **opts)
                with self.assertRaises(issuer.IssuanceRefused):
                    issuer._read_file(fd, "source", **opts)
                raw.chmod(0o400)
                self.assertEqual(issuer._read_file(fd, "source", **opts), b"fixture bytes")
            finally:
                os.close(fd)
