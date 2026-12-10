"""Rehearse real v1 custody alongside distinct digest-pinned v2 source."""
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests.test_custody_transition_issuer import IssuerTests, sha
from tools.runner_fleet import custody_coexistence as source
from tools.runner_fleet.custody_transition import canonical


class CoexistenceTests(unittest.TestCase):
    def setUp(self):
        f = IssuerTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f = f
        self.package = "_legacy_custody_fixture"
        self.install = f.root / self.package
        self.v2 = f.root / "v2-source"
        self.v2.mkdir()
        self.legacy_root = self.install / "tools/runner_fleet"
        self.legacy_root.mkdir(parents=True)
        base = "ca221100fa41117f9d8e1b98b05acef885b0e7ff"
        paths = subprocess.check_output(
            ["git", "ls-tree", "-r", "--name-only", base, "--", "tools/fleet.py", "tools/runner_fleet"],
            text=True,
        ).splitlines()
        for name in paths:
            path = self.install / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(subprocess.check_output(["git", "show", f"{base}:{name}"]))
        shutil.copyfile(source.__file__, self.legacy_root / "custody_coexistence.py")
        sys.path.insert(0, str(f.root))
        self.addCleanup(self.cleanup_imports)
        self.loader = self.old("custody_coexistence")
        self.backend = self.old("image_maintenance")
        stage = self.old("stage_image")
        policy = json.loads(f.m.policy_path.read_bytes())
        policy["source_participants"].update(self.backend.source_fingerprints())
        self.policy = policy
        f.m.policy_path.chmod(0o600)
        f.m.policy_path.write_bytes(canonical(policy))
        f.m.policy_path.chmod(0o400)
        self.m = self.backend.ImageMaintenance.for_test(
            f.root, owner_uid=f.m.owner_uid, group_gid=f.m.group_gid,
        )
        self.previous = f.root / "previous.py"
        self.previous.write_bytes(Path(f.plan["legacy_dispatcher_path"]).read_bytes())

        # New generation under the exact retained v1 implementation/policy.
        donor = f.fixture
        donor.source.chmod(0o600)
        donor.source.write_bytes(b"distinct exact v1 rehearsal image")
        donor.source.chmod(0o444)
        self.image_sha = sha(donor.source.read_bytes())
        pins = donor.pins | {"sha256": self.image_sha}
        donor.manifest.chmod(0o600)
        donor.manifest.write_bytes(canonical({"candidate_path": str(donor.source), **pins}))
        donor.manifest.chmod(0o444)
        with patch.object(self.m, "seal_file", side_effect=donor._seal_fixture):
            self.image, manifest = stage.stage_image(donor.source, donor.manifest,
                state=stage.ReadOnlyStagingLedger(f.state.directory), maintenance=self.m,
                expected_pins=pins, ordinary_generation=True)
        receipt = self.image.parent / "qualification.json"
        self.retained = {p: p.read_bytes() for p in (self.image, manifest, receipt, f.m.policy_path)}
        legacy = json.loads(self.retained[receipt])
        self.worker = self.v2 / "dispatcher.py"
        worker_root = os.getenv("STRIX_CORE_WORKER_REHEARSAL")
        self.worker.write_bytes(
            (Path(worker_root) / "tools/strix_pilot.py").read_bytes() if worker_root else f.worker.read_bytes()
        )
        if worker_root:
            f.cohort["workflow_id"] = 417698608
        modules = {}
        for name in source.MODULES:
            file = self.v2 / (name + ".py")
            raw = (Path(source.__file__).parent / file.name).read_bytes()
            file.write_bytes(raw)
            modules[name] = sha(raw)
        self.assertNotEqual(modules["state"], policy["source_participants"]["state"])
        replacement = json.loads(canonical(policy))
        replacement["source_participants"].update(dispatcher=sha(self.worker.read_bytes()),
                                                  state=modules["state"])
        pinned = dict(dispatcher_sha256=sha(self.worker.read_bytes()),
                      verifier_sha256=f.plan["verifier_sha256"], writer_policy_sha256=sha(canonical(replacement)))
        oldsha = sha(self.retained[receipt])
        oldworker = policy["source_participants"]["dispatcher"]
        record = canonical({"version": 2, "scope": f.plan["scope"], "epoch": f.plan["epoch"],
            "predecessor": dict(receipt_sha256=oldsha, dispatcher_sha256=oldworker,
                                writer_policy_sha256=legacy["writer_policy_sha256"]),
            "candidate": pinned, "preserved": {k: legacy[k] for k in (
                "image_sha256", "image_identity", "manifest_sha256", "manifest_identity",
                "directory_identity", "custody_lock", "legacy_boundary",
            )}})
        selector = canonical(dict(epoch=f.plan["epoch"], record_sha256=sha(record),
            legacy_dispatcher_sha256=oldworker, legacy_receipt_sha256=oldsha, job_cohort=f.cohort, **pinned))
        f.final.mkdir(mode=0o750)
        for name, raw in (("selection.json", selector), ("writer-policy.json", canonical(replacement)),
                          ("sha256-" + sha(record) + ".json", record)):
            (f.final / name).write_bytes(raw)
            (f.final / name).chmod(0o444)
        self.activation = self.v2 / source.ACTIVATION_NAME
        data = dict(version=2, selector_sha256=sha(selector), legacy_policy_sha256=sha(canonical(policy)),
                    dispatcher=str(self.worker), legacy_dispatcher=str(self.previous),
                    dispatcher_sha256=pinned["dispatcher_sha256"], modules=modules, ledger=str(f.state.directory))
        self.activation.write_bytes(canonical(data))
        self.activation.chmod(0o444)
        self.pin = sha(self.activation.read_bytes())

    def old(self, name):
        return importlib.import_module(self.package + ".tools.runner_fleet." + name)

    def cleanup_imports(self):
        sys.path.remove(str(self.f.root))
        for name in tuple(sys.modules):
            if name.startswith((self.package, source.V2)):
                del sys.modules[name]

    def prepare(self, pin="", worker=None):
        return self.loader.prepare_candidate(self.m, pin or self.pin,
            executing_dispatcher=worker or self.worker, v2_root=self.v2)

    def test_actual_v1_and_v2_paths_with_sqlite_reservation(self):
        old_state = self.old("state")
        c = self.prepare()
        self.assertIs(sys.modules[old_state.__name__], old_state)
        self.assertIsNot(c.state_class, old_state.State)
        self.assertIs(sys.modules[source.V2 + ".image_maintenance"], self.backend)
        with self.assertRaisesRegex(ValueError, "ledger_not_reviewed"):
            c.open_state(self.f.root)
        s = c.open_state(self.f.state.directory)
        self.addCleanup(s.db.close)
        cohort = self.f.cohort
        job = {k: v for k, v in cohort.items() if k != "job_ids"} | {"id": 123}
        with self.assertRaisesRegex(ValueError, "job_outside_reviewed_scope"):
            c.gate.worker(s, self.image, self.image_sha, self.worker, job | {"attempt": 9})
        proof = c.gate.worker(s, self.image, self.image_sha, self.worker, job)
        raw = {"repository": cohort["repository"], "id": 123, "run_attempt": job["attempt"],
               "head_sha": job["head_sha"]}
        details = dict(image_path=str(self.image), image_sha256=self.image_sha,
                       run_id=job["run_id"], workflow_id=job["workflow_id"])
        with self.assertRaisesRegex(ValueError, "invalid durable image reference"):
            s.reserve(raw | {"run_attempt": 9}, details=details, custody_proof=proof)
        self.assertEqual(self.f.state.all_resources(), [])
        row = s.reserve(raw, details=details, custody_proof=proof)
        self.assertEqual(row["details"]["image_reference_v1"]["sha256"], self.image_sha)
        self.assertEqual({p: p.read_bytes() for p in self.retained}, self.retained)

    @unittest.skipUnless(os.getenv("STRIX_CORE_WORKER_REHEARSAL"), "separate worker checkout required")
    def test_actual_serial_launch_adapter_into_real_state(self):
        self.assertFalse(self.f.state.all_resources())
        payload = {"fixture_root": str(self.f.root), "pin": self.pin, "scope": self.f.cohort,
                   "image": str(self.image), "sha": self.image_sha}
        mode = ["-O"] if not __debug__ else []
        subprocess.run([sys.executable, *mode, "-B", "-m", "tests.strix_custody_serial_launcher_fixture"],
            input=json.dumps(payload), text=True, check=True, cwd=os.environ["STRIX_CORE_WORKER_REHEARSAL"])
        self.assertEqual(len(self.f.state.all_resources()), 1)
        self.assertEqual({p: p.read_bytes() for p in self.retained}, self.retained)

    def test_wrong_activation_dispatcher_or_v2_bytes_never_open(self):
        with self.assertRaisesRegex(ValueError, "source_digest_mismatch"):
            self.prepare("0" * 64)
        with self.assertRaisesRegex(ValueError, "executing_dispatcher_not_reviewed"):
            self.prepare(worker=self.previous)
        with (self.v2 / "state.py").open("ab") as output:
            output.write(b"# fixture drift\n")
        with self.assertRaisesRegex(ValueError, "source_digest_mismatch"):
            self.prepare()
        self.assertNotIn(source.V2, sys.modules)
        self.assertEqual(self.f.state.all_resources(), [])

    def test_missing_selected_candidate_never_opens_state(self):
        (self.f.final / "selection.json").unlink()
        with self.assertRaises(FileNotFoundError):
            self.prepare()
        self.assertNotIn(source.V2, sys.modules)
        self.assertEqual(self.f.state.all_resources(), [])

    def test_candidate_cannot_mask_v1_fingerprint_drift(self):
        with (self.legacy_root / "state.py").open("ab") as output:
            output.write(b"# fixture v1 drift\n")
        with self.assertRaisesRegex(self.backend.ImageMaintenanceError, "fingerprints differ"):
            self.prepare()
        self.assertNotIn(source.V2, sys.modules)
        self.assertEqual(self.f.state.all_resources(), [])
