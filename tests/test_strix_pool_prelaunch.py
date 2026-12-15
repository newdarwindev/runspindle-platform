"""Exercise the host script as a file. Never touch a real unit, disk or runner."""

from contextlib import nullcontext
from pathlib import Path
import json
import runpy
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest import TestCase
from unittest.mock import Mock, patch

from tools.strix_ordinary import admission, pool_host, pool_recovery, witness, release as rel


def digest(data):
    return rel.sha(rel.canonical(data))


class EntryTests(TestCase):
    def exercise(self, slot, mib, repo, name, *, change=None):
        # Importing pool_host as a package in this test would conceal relative
        # imports that fail when systemd calls the script by absolute path.
        entry = runpy.run_path(pool_host.__file__)["main"]
        self.assertFalse(entry.__globals__["__package__"])
        identity = "1" * 32
        sha = {
            "runspindle-core": "744358f5cf2653f7bb39d38323b9331271967e7d",
            "runspindle-browser": "ef7080f2f8d334f5e9353e06fe187afd8e1065b1",
            "runspindle-console": "dcd890f5ade00e4c9a77cf511d6cedac38303597",
            "runspindle-tether": "ad80e49b7eb14a02eb57bfc1e554b92f58c0203a",
        }[repo]
        package = dict(
            image=rel.IMAGE,
            pool=dict(
                continuous=dict(
                    version=3,
                    small_mib=1856,
                    core_build_mib=2240,
                    core_rust_mib=2944,
                    core_rust_disk_gib=26,
                    core_swap_mib=2048,
                    compact_mib=1600,
                    build_mib=3584,
                )
            ),
            repos={"newdarwindev/" + repo: dict(workflow_id=7, workflows={sha: dict(jobs=[name])})},
        )
        c = dict(
            slot=slot,
            id=12,
            name="validation / " + name,
            repository=repo,
            workflow_id=7,
            workflow=sha,
            release=digest(package),
            limit=mib << 20,
        )
        if mib in (2240, 2944):
            c["guest_swap_mib"] = 2048
        c.update(change or {})
        row = dict(
            id=identity,
            runner_name="runspindle-fleet-" + identity,
            slot=slot,
            requested_job=12,
            phase="starting",
            repository=repo,
            details=dict(
                image_sha256=rel.IMAGE,
                memory_limit_bytes=mib << 20,
                guest_disk_gib=26 if mib == 2944 else 24,
                workflow_id=7,
                serial_claim=c,
                direct_batch=None,
                isolated_direct_pilot=True,
            ),
        )
        helper = Mock()
        maintenance = Mock()
        maintenance.production.return_value.locked.return_value = nullcontext()
        with TemporaryDirectory() as path:
            root = helper.ROOT = Path(path).resolve()
            guest = root / "slots" / str(slot)
            guest.mkdir(parents=True)
            for filename in ("seed.iso", "disk.qcow2"):
                (guest / filename).touch()
            with (
                patch.dict(
                    entry.__globals__,
                    dict(
                        BASE=rel.RELEASES / "example",
                        sys=Obj(flags=Obj(isolated=True, dont_write_bytecode=True), path=[]),
                        os=Obj(geteuid=lambda: 0, umask=Mock(), environ={}),
                        read_claim=lambda *_: row,
                    ),
                ),
                patch.dict(
                    sys.modules, {"runner_fleet.image_maintenance": Obj(ImageMaintenance=maintenance)}
                ),
                patch.object(rel, "verify", return_value=package),
                patch.object(rel, "STATE", root),
                patch.object(pool_host, "load_helper", return_value=helper),
                patch.object(witness, "marker", return_value=[identity]),
                patch.object(witness, "absent"),
            ):
                entry(["start", str(slot), identity])
                entry(["stop", str(slot), identity])
                helper.verify_network.assert_called_once_with()
                helper.stop.assert_called_once_with(slot, identity)
                helper.start.assert_called_once_with(slot, identity, profile=pool_host.PROFILES[mib])

    def test_regular_pathname_launch_and_teardown(self):
        for args in [
            (0, 2944, "runspindle-core", "rust"),
            (3, 2944, "runspindle-core", "rust"),
            (1, 2240, "runspindle-core", "auth_2"),
            (3, 2240, "runspindle-core", "mutation_1"),
            (2, 1856, "runspindle-browser", "quality"),
            (3, 1600, "runspindle-console", "mutation_1"),
            (1, 3584, "runspindle-tether", "quality"),
        ]:
            with self.subTest(args=args):
                self.exercise(*args)

    def test_wrong_owner_image_contract_or_slot_never_launches(self):
        for change in [
            dict(workflow_id=6),
            dict(name="quality"),
            dict(repository="runspindle-tether"),
            dict(name="validation / other"),
            dict(release="e" * 64),
            dict(limit=3072 << 20),
            dict(guest_swap_mib=2048),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.exercise(3, 1856, "runspindle-browser", "quality", change=change)
        for slot, mib, repo, name in [
            (0, 1600, "runspindle-browser", "quality"),
            (2, 1856, "runspindle-core", "auth_2"),
            (3, 3584, "runspindle-tether", "quality"),
            (0, 3584, "runspindle-console", "quality"),
            (0, 2240, "runspindle-tether", "rust"),
            (3, 2240, "runspindle-core", "rust"),
            (3, 2944, "runspindle-core", "auth_3"),
            (3, 2240, "runspindle-core", "auth_6"),
        ]:
            with self.assertRaises(ValueError):
                self.exercise(slot, mib, repo, name)
        for size in (None, 4096, 2048.0):
            with self.assertRaises(ValueError):
                self.exercise(3, 2944, "runspindle-core", "rust", change=dict(guest_swap_mib=size))
        for slot, repo in [(3, "runspindle-core"), (0, "runspindle-tether")]:
            with self.assertRaises(ValueError):
                self.exercise(slot, 6400, repo, "rust")


class PrelaunchTests(TestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE events(id INTEGER PRIMARY KEY,kind,resource);
            CREATE TABLE control(key PRIMARY KEY,value);
            CREATE TABLE resources(id,repository,slot,phase,runner_name,requested_job,details,created);
        """)
        self.tmp = tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.enterContext(patch.object(witness, "STORE", self.folder))
        self.enterContext(patch.object(rel, "read", side_effect=lambda p: p.read_bytes()))
        self.owner = ["e" * 32, 1, 2, 3]
        self.identity = dict(id=1, run_id=2, attempt=1, head_sha="a" * 40, workflow_id=7)
        self.repo = "runspindle-console"
        self.name = "validation / quality"
        self.keys = admission.claim_keys(self.identity, self.name, self.repo)
        self.rid = rid = "f" * 32
        claim = self.identity | dict(
            repository=self.repo, name=self.name, generation="g", slot=3, release="b" * 64
        )
        report = dict(resource=rid, cleanup="uncertain", error="CalledProcessError")
        files = {"disk.qcow2": [1, 2, 3], "seed.iso": [1, 3, 4]}
        self.details = d = dict(
            serial_claim=claim,
            pilot_result=report,
            prelaunch_unassigned=True,
            image_sha256=rel.IMAGE,
            image_reference_v1=dict(state="released"),
            image_reference_audit=True,
            retention_custody_verified=True,
            guest_payload_disposal_complete=True,
            image_retained_dependencies_v1=[],
            guest_payload_disposal=dict(files=files),
        )
        self.decision = choice = dict(job=1, released=7, release=claim["release"], owner=self.owner)
        self.package = dict(image=rel.IMAGE, pool=dict(continuous=True), prelaunch={rid: choice})
        for i, phase in enumerate(["before", "after"]):
            obs = dict(
                phase="prelaunch-" + phase,
                resource=rid,
                owner=self.owner,
                boot="boot",
                checked_ns=100 + i,
                reservation=1,
                job=1,
                run=2,
                claim=claim,
                slot=3,
                generation="g",
                release=claim["release"],
                report=digest(report),
                vm_absent=True,
                files={} if i else {k: v + ["checksum"] for k, v in files.items()},
            )
            choice[phase] = d["prelaunch_" + phase] = digest(obs)
            (self.folder / (rid + ".prelaunch-" + phase + ".json")).write_bytes(rel.canonical(obs))
        choice["details"] = digest(d)
        for key in self.keys:
            db.execute(
                "INSERT INTO control VALUES(?,?)",
                (key, json.dumps(claim | dict(resource=rid, reservation=1))),
            )
        for kind in ["reserved", "starting", "uncertain", "cleaning", "cleaning", "cleaning", "destroyed"]:
            db.execute("INSERT INTO events(kind,resource) VALUES(?,?)", (kind, rid))
        self.row = dict(
            id=rid,
            repository=self.repo,
            slot=3,
            phase="destroyed",
            runner_name="runspindle-fleet-" + rid,
            requested_job=1,
            details=json.dumps(d),
            created=2,
        )
        db.execute("INSERT INTO resources VALUES(?,?,?,?,?,?,?,?)", tuple(self.row.values()))

    def retry(self):
        return admission.remaining_keys(
            self.db, self.identity, self.name, self.repo, [self.row], self.package
        )

    def test_original_index_and_physical_owner_remain_distinct(self):
        self.assertEqual(self.retry(), tuple(k + ":after:" + self.rid for k in self.keys))
        self.db.execute(
            "INSERT INTO resources VALUES(?,?,3,'destroyed','old',0,'{}',1)", (self.owner[0], self.repo)
        )
        guard = Obj(package=self.package | dict(recovery=dict(file="record")))
        owners = [["x", 1, 1, 1] for _ in range(3)] + [self.owner]
        for i in range(3):
            self.db.execute(
                "INSERT INTO resources VALUES('x',?,?,'destroyed','old',0,'{}',1)", (self.repo, i)
            )
        (self.folder / "record").write_bytes(rel.canonical(dict(owners=owners)))
        with patch.object(rel, "RUNTIME", self.folder):
            admission.SerialAdmission.check_slots(guard, Obj(db=self.db), dict(owners=owners), {})
            for edit in (
                "update resources set phase='starting' where created=1 and slot=3",
                "delete from resources where created=1 and slot=3",
            ):
                self.db.execute(edit)
                with self.assertRaises(ValueError):
                    admission.SerialAdmission.check_slots(guard, Obj(db=self.db), dict(owners=owners), {})

    def test_missing_permission_or_changed_job_is_a_hold(self):
        self.identity["id"] = 99
        with self.assertRaises(ValueError):
            self.retry()
        self.identity["id"] = 1
        self.package.pop("prelaunch")
        with self.assertRaises(ValueError):
            self.retry()

    def test_changed_claim_even_with_updated_digest_is_a_hold(self):
        for changed in [
            dict(runner_id=55),
            dict(vm_start={}),
            dict(guest_pins={}),
            dict(prelaunch_unassigned=False),
            dict(image_retained_dependencies_v1=[{}]),
        ]:
            d = self.details | changed
            self.row["details"] = json.dumps(d)
            self.decision["details"] = digest(d)
            with self.assertRaises(ValueError):
                self.retry()

    def test_conflicting_observations_and_modified_history(self):
        for phase in ("start", "stop"):
            conflict = self.folder / (self.rid + "." + phase + ".json")
            conflict.touch()
            with self.assertRaises(ValueError):
                self.retry()
            conflict.unlink()
        self.db.execute("UPDATE events SET kind='registered' WHERE id=3")
        with self.assertRaises(ValueError):
            self.retry()
        self.db.execute("UPDATE events SET kind='uncertain' WHERE id=3")
        self.db.execute("UPDATE control SET value='{}'")
        with self.assertRaises(ValueError):
            self.retry()

    def test_disposition_must_have_both_root_observations(self):
        self.assertTrue(pool_recovery.prelaunch(self.db, self.row, self.package, self.keys))
        (self.folder / (self.rid + ".prelaunch-after.json")).write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.retry()
