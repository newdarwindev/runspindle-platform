"""Successor-only offline checks using the existing signed worker replay."""
from contextlib import redirect_stdout
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout_v2 as layout
from build import require, sha

require(sys.argv[1:] == ["v2", "handoff"] and Path.cwd().parent == layout.ROOT, "wrong fixture")
layout.REVIEW = Path.cwd() / "handoff.json"
import layout_replay_v2 as h

r = h.r
r.SUPPORT = r.ROOT / "successor"
require(r.SUPPORT.resolve(strict=True) == r.SUPPORT, "aliased Git fixture")
rollback = r.ROOT / "rollback"
package = rollback / "support/tools/runner_fleet/__init__.py"
spec = importlib.util.spec_from_file_location("rollback_support", package)
sys.modules[spec.name] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sys.modules[spec.name])
from rollback_support import image_maintenance as previous, ordinary_generation as original


class Handoff(h.Signed):
    def setUp(self):
        super().setUp()
        self.assertEqual(h.d.SUPPORT_SHA, h.REPORT["support_revision"])
        self.assertEqual(h.d.SUPPORT, r.SUPPORT)
        self.assertEqual(sha(Path(h.d.__file__).read_bytes()), self.policy["source_participants"]["dispatcher"])
        writers = {key: self.policy[key] for key in ("source_participants", "external_participants")}
        self.assertEqual(writers, h.REPORT["writer_inputs"])
        self.assertEqual(sha(h.generation.canonical(writers)), h.REPORT["writer_inputs_sha256"])

    def test_dirty_successor_refused_by_worker(self):
        extra = r.SUPPORT / "unreviewed-fixture"
        with extra.open("xb") as stream:
            stream.write(b"dirty")
        try:
            with self.assertRaisesRegex(RuntimeError, "reviewed fleet support checkout changed"):
                self.dispatch()
        finally:
            extra.unlink()
        self.assertFalse(self.manager_locks)
        self.empty()

    def test_official_stage_preview_is_closed(self):
        from runner_fleet import stage_image
        stream = io.StringIO()
        with redirect_stdout(stream):
            self.assertEqual(stage_image.main(["--ordinary-generation"]), 2)
        self.assertEqual(json.loads(stream.getvalue())["status"], "blocked")
        self.assertEqual(stage_image.DONOR_SHA256, r.IMAGE)
        self.assertEqual(stage_image.PINNED_DONOR_PINS, json.loads((r.INPUTS / r.POLICY).read_bytes())["image"])
        self.empty()

    def test_same_lock_same_image_both_generations(self):
        # Build the original certificate with the rollback modules under their own
        # original participant set. Only disposable test names are moved here.
        old_worker = rollback / layout.WORKER
        old_policy = deepcopy(self.policy)
        old_policy["source_participants"] = previous.source_fingerprints() | {
            "dispatcher": sha(old_worker.read_bytes())}
        writers = {k: old_policy[k] for k in ("source_participants", "external_participants")}
        self.assertEqual(sha(original.canonical(writers)), h.REPORT["previous_writer_inputs_sha256"])
        old_file = self.m.policy_path.with_name("predecessor.json")
        self.seal(old_file, original.canonical(old_policy))
        self.mock(previous, "LOCK_PATH", self.m.lock_path)
        self.mock(previous, "POLICY_PATH", old_file)
        for mod in (previous, original):
            self.mock(mod, "_trusted_parent", h.maintenance._trusted_parent)
        self.mock(previous.ImageMaintenance, "immutable_file", staticmethod(self.m.immutable_file))
        old = previous.ImageMaintenance(self.m.lock_path, old_file, trusted_root=self.m.trusted_root,
                                        owner_uid=self.m.owner_uid, group_gid=self.m.group_gid)
        new_raw = self.certificate.read_bytes()
        successor = self.certificate.with_name("successor-fixture.json")
        predecessor = self.certificate.with_name("predecessor-fixture.json")
        self.certificate.rename(successor)
        with old.locked(exclusive=False, participant="dispatcher", participant_path=old_worker):
            before = original.certificate(old, self.image, self.manifest, r.IMAGE, original.freeze_legacy([]))
            old_raw = original.canonical(before)
            self.seal(self.certificate, old_raw)
            original.verify_admission(old, [], self.image, r.IMAGE)
        after = json.loads(new_raw)
        fields = h.REPORT["generation_receipt_fields"]
        self.assertEqual(set(before), set(after))
        self.assertEqual(set(fields), set(after))
        for key in ("version", "namespace", "image_sha256"):
            self.assertEqual(fields[key], after[key])
        for key in ("directory_identity", "image_identity", "manifest_identity"):
            self.assertEqual(len(fields[key]), len(after[key]))
        for key in ("custody_lock", "legacy_boundary"):
            self.assertEqual(set(fields[key]), set(after[key]))
        self.assertEqual({k for k in before if before[k] != after[k]}, {"writer_policy_sha256"})
        self.assertEqual(before["writer_policy_sha256"], sha(old_file.read_bytes()))
        self.assertEqual(after["writer_policy_sha256"], sha(self.m.policy_path.read_bytes()))
        with self.assertRaises(SystemExit) as blocked:
            self.dispatch()
        self.assertIsInstance(blocked.exception.__cause__.__cause__, h.maintenance.ImageMaintenanceError)
        self.assertIn("no longer matches custody", str(blocked.exception.__cause__.__cause__))
        with self.open_state() as state, state.lock():
            with self.assertRaisesRegex(h.support.SchemaRejected, "invalid durable image reference"):
                state.reserve(self.rows["auth_2"] | {"repository": h.v.SHORT}, details=self.details)
        self.empty()
        self.certificate.rename(predecessor)
        successor.rename(self.certificate)
        self.assertEqual(new_raw, self.certificate.read_bytes())
        self.finish("auth_2")
        # Explicit rollback of fixture evidence only. Retain the committed claim.
        self.certificate.rename(successor)
        predecessor.rename(self.certificate)
        with self.open_state() as state, old.locked(exclusive=False, participant="dispatcher",
                                                    participant_path=old_worker):
            original.verify_admission(old, state.all_resources(), self.image, r.IMAGE)
            self.assertFalse(state.active())
            self.assertIsNotNone(state.get(h.v.ATTEMPT + ":claim:auth_2"))
        self.assertEqual(self.certificate.read_bytes(), old_raw)
        self.assertEqual(successor.read_bytes(), new_raw)
        print(json.dumps(dict(synthetic=True, old_policy=before["writer_policy_sha256"],
                              successor_policy=after["writer_policy_sha256"],
                              old_receipt=sha(old_raw), successor_receipt=sha(new_raw)),
                         sort_keys=True), flush=True)


if __name__ == "__main__":
    h.Signed = Handoff
    h.signed()
    r.check_tree()
