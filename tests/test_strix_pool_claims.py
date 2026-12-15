"""Exercise the pool's atomic claim code against the fleet schema and realistic image references."""

from contextlib import ExitStack
from pathlib import Path
import sqlite3
import json
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import time
from unittest import TestCase
from unittest.mock import Mock, patch

from tools.runner_fleet.state import State
from tools.strix_ordinary import admission, pool_admission as pool, release as rel


class Storage:
    test_only = False

    @staticmethod
    def image_reference(image, digest):
        return {"path": str(image), "sha256": digest, "state": "active"}


class ReservationTests(TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(TemporaryDirectory()))
        state = self.state = State(root)
        self.stack.callback(state.db.close)
        state.image_maintenance = Storage()
        # The deployed state provides all_resources over this same schema.
        state.all_resources = lambda: [
            dict(r) | {"details": json.loads(r["details"])}
            for r in state.db.execute("SELECT * FROM resources ORDER BY created")
        ]
        state.image_maintenance.trusted_root = root
        self.image = root / "images" / "fixture"
        self.image.parent.mkdir()
        self.image.write_bytes(b"test")
        self.verify = Mock()
        modules = {
            "runner_fleet.image_maintenance": SimpleNamespace(ImageMaintenance=Storage),
            "runner_fleet.ordinary_generation": SimpleNamespace(
                verify_admission=self.verify, paths=lambda root, digest: (self.image, None, None)
            ),
        }
        self.stack.enter_context(patch.dict(sys.modules, modules))

    def request(self, slot, job_id, *, name=None):
        name = name or str(job_id)
        key = dict(id=job_id, run_id=10, workflow_id=7, head_sha="1" * 40, attempt=2)
        job = dict(
            id=job_id,
            run_id=10,
            head_sha="1" * 40,
            run_attempt=2,
            labels=["exact-" + name],
            status="queued",
            name=name,
            repository="fixture",
        )
        scope = key | dict(
            slot=slot, name=name, repository="fixture", label=job["labels"][0], generation="f" * 32
        )
        limit = 2304 << 20
        guard = SimpleNamespace(
            state=self.state,
            job=job,
            identity=key,
            locked=True,
            worker_proof=object(),
            image=self.image,
            repo="fixture",
            digest=rel.IMAGE,
            limit=limit,
            slot=slot,
            ordinary=True,
            route=SimpleNamespace(workflow_id=7),
            keys=admission.claim_keys(key, name, "fixture"),
            checked=time.monotonic(),
            reservation=Mock(),
            verify_selected=Mock(),
            scope=lambda: scope,
        )
        details = dict(
            image_path=str(self.image),
            image_sha256=rel.IMAGE,
            run_id=10,
            direct_batch=None,
            memory_limit_bytes=limit,
            workflow_id=7,
        )
        return guard, job, details

    def test_four_slots_have_one_fresh_verification_and_two_claims_each(self):
        for i in range(4):
            guard, job, details = self.request(i, 101 + i)
            with self.state.lock():
                resource = pool.reserve(self.state, guard, job, details)
            self.assertEqual(resource["slot"], i)
            self.assertEqual(resource["details"]["serial_claim"], guard.scope())
            self.assertEqual(resource["details"]["image_reference_v1"]["state"], "active")
            self.assertEqual(guard.reservation.call_count, 1)
            self.assertEqual(guard.verify_selected.call_count, 1)
            for k in guard.keys:
                saved = self.state.get(k)
                self.assertEqual(saved["reservation"], guard.reservation_id)
                self.assertEqual(saved["resource"], resource["id"])
        self.assertEqual(len(self.state.active()), 4)
        self.assertEqual([len(row.args[1]) for row in self.verify.call_args_list], [0, 1, 2, 3])

    def test_occupied_slot_job_or_job_name_is_not_replaced(self):
        with self.state.lock():
            pool.reserve(self.state, *self.request(0, 100))
            for request in (self.request(1, 100), self.request(0, 102), self.request(1, 104, name="100")):
                with self.assertRaises(sqlite3.IntegrityError):
                    pool.reserve(self.state, *request)
            self.assertEqual(len(self.state.active()), 1)
            self.assertEqual(self.state.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)

    def test_rollback_on_expired_source_or_changed_selector(self):
        with self.state.lock():
            for key in ("time", "selection", "proof", "custody", "locked"):
                guard, job, details = self.request(0, 100)
                self.verify.side_effect = None
                if key == "time":
                    guard.checked -= 60
                if key == "selection":
                    guard.verify_selected.side_effect = ValueError
                if key == "proof":
                    guard.worker_proof = None
                if key == "custody":
                    self.verify.side_effect = ValueError
                if key == "locked":
                    guard.locked = False
                with self.assertRaises(ValueError):
                    pool.reserve(self.state, guard, job, details)
                for table in ("resources", "events", "control"):
                    self.assertEqual(self.state.db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_reject_wrong_image_or_profile(self):
        guard, job, details = self.request(0, 102)
        for change in (
            dict(image_sha256="b" * 64),
            dict(run_id=100),
            dict(workflow_id=900),
            dict(direct_batch="other"),
            dict(memory_limit_bytes=1),
        ):
            with self.assertRaises(ValueError):
                pool.reserve(self.state, guard, job, details | change)
        self.verify.assert_not_called()
