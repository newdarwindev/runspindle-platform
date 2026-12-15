"""Use synthetic service and assignment data only."""

import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tools import strix_slots as slots


def current(job, observed=96):
    claim = dict(id=job, release="test", run_id=24, name="validation / component")
    info = dict(
        id=job,
        runner_id=100 + job,
        status="in_progress",
        observed_at=observed,
        started_at="1970-01-01T00:01:20Z",
        private="omitted",
    )
    return dict(
        serial_claim=claim,
        runner_id=100 + job,
        job_observation=info,
        vm_start=dict(boot="test", monotonic_us=50_000_000),
        secret="omitted",
    )


def lanes():
    return [dict(slot=i, job=None, phase="idle", vm=True) for i in slots.SLOTS]


def row(i, data, phase="registered"):
    return i, i + 1, "example", phase, json.dumps(data)


class SlotsTests(TestCase):
    def test_intervals_do_not_extrapolate_a_late_read(self):
        items = lanes()
        history = slots.populate(
            [row(i, current(i + 1, 96 + i)) for i in slots.SLOTS], items, "test", "test", 0, 100, 0
        )
        self.assertEqual(history["guest"]["seconds"], [50, 0, 0, 0, 50])
        self.assertEqual(history["actions"]["seconds"], [81, 1, 1, 1, 16])
        self.assertEqual(items[0]["age"], 4)
        self.assertNotIn("omitted", json.dumps(items))
        self.assertEqual({x["runner"] for x in items}, {101, 102, 103, 104})

    def test_new_slot_at_exact_teardown_never_overlaps_old_guest(self):
        self.assertEqual(slots.overlap([(2, 0, 6), (2, 6, 17)], 1, 10)["seconds"], [0, 9, 0, 0, 0])
        with self.assertRaises(ValueError):
            slots.overlap([(2, 0, 8), (2, 7, 17)], 1, 10)

    def test_completed_remote_overrides_last_in_progress_and_stale_preflight(self):
        d = current(1)
        d["pilot_result"] = dict(
            vm_stop=dict(boot="test", monotonic_us=93_000_000),
            job=dict(
                id=1,
                run_id=24,
                runner_id=101,
                started_at="1970-01-01T00:01:20Z",
                completed_at="1970-01-01T00:01:27Z",
            ),
        )
        items = lanes()
        items[0].update(job=1, phase="preflight", vm=False)
        history = slots.populate([row(0, d, "destroyed")], items, "test", "test", 0, 100, 0)
        self.assertIsNone(items[0]["job"])
        self.assertEqual(items[0]["phase"], "idle")
        self.assertEqual(history["guest"]["seconds"][1], 43)
        self.assertEqual(history["actions"]["seconds"][1], 7)
        d["pilot_result"]["job"]["runner_id"] = 5
        self.assertEqual(
            slots.populate([row(0, d, "destroyed")], items, "test", "test", 0, 100, 0)["actions"]["mean"], 0
        )

    def test_stale_or_missing_observation_never_invents_execution(self):
        for change in (dict(runner_id=77), dict(id=73), dict(observed_at=117)):
            d = current(1)
            d["job_observation"].update(change)
            self.assertEqual(slots.assignment(d, 1, 100), (101, None, None))
        with self.assertRaises(ValueError):
            slots.populate([row(0, current(1))], lanes(), "other", "test", 0, 100, 0)
        items = lanes()
        self.assertEqual(
            slots.populate([row(0, current(1))], items, "test", "new-boot", 0, 100, 0)["guest"]["mean"], 0
        )
        self.assertEqual(items[1]["phase"], "unmatched")

    def test_drains_and_holds_forget_unstarted_work(self):
        records = [
            (1, dict(event="occupancy", slots={"0": 1, "1": 2}, waiting=3)),
            (2, dict(event="pickup", slot=2, job=3)),
            (3, dict(event="worker_held", job=1)),
        ]
        self.assertEqual(slots.summarize(records), ({1: 2, 2: 3}, 3, "worker_held"))
        for event in ["drained", "hold", "quota_pause"]:
            self.assertEqual(slots.summarize(records + [(4, dict(event=event))]), ({}, None, event))
        self.assertEqual(slots.events("", "inventory", 1), [])

    def test_snapshot_ro_and_selector_change(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "release.json"
            source.write_text(json.dumps(dict(release="example", digest="test")))
            dbfile = root / "ledger"
            with sqlite3.connect(dbfile) as db:
                db.execute(
                    "create table resources(slot,requested_job,repository,phase,details,created,updated)"
                )
                db.execute("insert into resources values(?,?,?,?,?,1,2)", row(2, current(3, 1)))
            db.close()
            before = dbfile.read_bytes()
            unit = dict(
                ActiveState="active",
                InvocationID="a" * 32,
                ExecMainStartTimestampMonotonic="1",
                NRestarts="0",
            )
            with (
                patch.object(slots, "service", return_value=unit) as svc,
                patch.object(slots, "events", return_value=[]),
                patch.object(slots, "GROUPS", root),
                patch.object(slots, "SELECTOR", source),
                patch.object(slots, "LEDGER", dbfile),
            ):
                view = slots.snapshot(900)
                self.assertEqual(view["observed"], 0)
                self.assertNotIn("omitted", json.dumps(view))
                self.assertEqual(dbfile.read_bytes(), before)
                svc.side_effect = [unit, unit | dict(InvocationID="b" * 32)]
                with self.assertRaises(ValueError):
                    slots.snapshot(900)
