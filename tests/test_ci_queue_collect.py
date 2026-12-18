from __future__ import annotations

import hashlib
import importlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing, redirect_stderr
from datetime import datetime, timezone
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from tools.runner_fleet import queue_collect as collector
from tools.runner_fleet.queue_snapshot import SnapshotError, snapshot

WORKFLOW = """jobs:
  part:
    name: validation / quality
  result:
    name: validation / strix-linux-x64
    needs: [part]
"""
RAW = WORKFLOW.encode()
BLOB = hashlib.sha1(f"blob {len(RAW)}\0".encode() + RAW).hexdigest()
HEAD = "a" * 40
REPO = {"id": 3, "full_name": "example/root"}
ROUTES = [
    {
        "repository": "example/root",
        "repository_id": 3,
        "workflow_id": 5,
        "workflow_blob": BLOB,
    }
]
RESOURCE = "c" * 32
GENERATION = "d" * 32
RUN_ID = 7
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)


def run() -> dict[str, Any]:
    return {
        "id": RUN_ID,
        "repository": REPO,
        "head_repository": REPO,
        "head_sha": HEAD,
        "head_branch": "main",
        "event": "push",
        "workflow_id": 5,
        "run_attempt": 1,
    }


def job(number: int, name: str, state: str, result: str | None) -> dict[str, Any]:
    return {
        "id": number,
        "name": name,
        "status": state,
        "conclusion": result,
        "run_id": RUN_ID,
        "run_attempt": 1,
        "head_sha": HEAD,
        "runner_id": 25 if state == "completed" else 0,
        "labels": ["synthetic-passive-label"],
        "admission": "eligible",
        "compatible_free_slot_ids": [1],
    }


def cache(jobs: list[dict[str, Any]], count: int = 2) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "observed_at": "2026-01-10T11:59:45Z",
        "inventory_complete": True,
        "complete_repositories": ["example/root"],
        "runs": [
            {
                "run": run(),
                "workflow_blob": BLOB,
                "workflow_source": WORKFLOW,
                "job_pages": [{"total_count": count, "jobs": jobs}],
            }
        ],
    }


def witness(phase: str, **extra: Any) -> bytes:
    return collector.canonical(
        {
            "phase": phase,
            "run": RUN_ID,
            "job": 11,
            "slot": 0,
            "attempt": 1,
            "resource": RESOURCE,
            "generation": GENERATION,
            "reservation": 27,
            "invocation": "test",
            "pid": 312,
            "boot": "test",
            "monotonic_us": 5,
            **extra,
        }
    )


class CollectorTest(unittest.TestCase):
    def test_verified_route_and_blob_are_not_admission(self) -> None:
        rows = [
            job(11, "validation / quality", "completed", "success"),
            job(12, collector.AGGREGATE, "queued", None),
        ]
        complete, ledger = collector.cached_jobs(cache(rows), ROUTES)
        self.assertTrue(complete)
        self.assertEqual(ledger[12]["route"], "matched")
        self.assertTrue(ledger[12]["identity_verified"])
        self.assertNotIn("admission", ledger[12])
        self.assertNotIn("compatible_free_slot_ids", ledger[12])
        self.assertEqual(
            collector.selected_route(run(), BLOB, "wrong source", ROUTES),
            ("unknown", True),
        )
        other = run() | {"head_repository": REPO | {"id": 23}}
        self.assertEqual(
            collector.selected_route(other, BLOB, WORKFLOW, ROUTES), ("unknown", False)
        )
        wrong_route = run() | {"workflow_id": 31}
        self.assertEqual(
            collector.selected_route(wrong_route, BLOB, WORKFLOW, ROUTES),
            ("unmatched", True),
        )
        complete, _ = collector.cached_jobs(cache(rows, count=3), ROUTES)
        self.assertFalse(complete)

    @unittest.skipUnless(find_spec("yaml"), "PyYAML absent")
    def test_main_aggregate_dependency_replay(self) -> None:
        aggregate = job(12, collector.AGGREGATE, "queued", None)
        for state, result, expected in (
            ("queued", None, "waiting_dependencies"),
            ("completed", "cancelled", "obsolete_tail"),
            ("completed", "success", "unknown"),
        ):
            with self.subTest(state=state, result=result):
                complete, jobs = collector.cached_jobs(
                    cache([job(11, "validation / quality", state, result), aggregate]),
                    ROUTES,
                )
                x = snapshot(
                    {
                        "schema_version": 1,
                        "observed_at": "2026-01-10T11:59:45Z",
                        "sources_complete": complete,
                        "slots": [{"id": i, "state": "free"} for i in range(4)],
                        "jobs": list(jobs.values()),
                    },
                    now=NOW,
                )
                self.assertEqual(x["rows"][1]["state"], expected)
                self.assertEqual(x["runnable"], 0)

    def test_read_only_ledger_and_independent_witness(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "fleet.sqlite"
            details = {
                "requested_source": {"head_sha": HEAD, "run_id": RUN_ID},
                "workflow_id": 5,
                "runner_id": 25,
                "serial_claim": {
                    "generation": GENERATION,
                    "repository": "root",
                    "id": 11,
                    "run_id": RUN_ID,
                    "attempt": 1,
                    "workflow_id": 5,
                    "head_sha": HEAD,
                    "slot": 0,
                },
                "guest_payload_disposal_complete": True,
                "retention_custody_verified": True,
                "pilot_result": {"cleanup": "verified"},
            }
            with closing(sqlite3.connect(path)) as db:
                db.execute(
                    "CREATE TABLE resources (id,repository,slot,requested_job,phase,details)"
                )
                db.execute(
                    "INSERT INTO resources VALUES (?,?,?,?,?,?)",
                    (RESOURCE, "root", 0, 11, "destroyed", json.dumps(details)),
                )
                db.commit()
            path.chmod(0o600)
            initial = path.read_bytes()
            st = path.stat()
            package = {
                "ledger": {
                    "fleet.sqlite": [st.st_dev, st.st_ino, st.st_uid, st.st_gid, 0o600]
                }
            }
            _, rows = collector.cached_jobs(
                cache(
                    [
                        job(11, "validation / quality", "completed", "success"),
                        job(12, collector.AGGREGATE, "queued", None),
                    ]
                ),
                ROUTES,
            )
            active, resources = collector.ledger_snapshot(path, package, rows)
            self.assertEqual(active, [])
            self.assertEqual(path.read_bytes(), initial)
            before = witness("start")
            after = witness(
                "stop", monotonic_us=10, start_digest=hashlib.sha256(before).hexdigest()
            )
            with (
                patch.object(collector, "root_directories"),
                patch.object(collector, "read_owned", side_effect=(before, after)),
            ):
                collector.add_local_facts(rows[11], resources[11], {0: "free"})
            self.assertEqual(rows[11]["teardown"], "verified")
            foreign = cache(
                [
                    job(11, "validation / quality", "completed", "success"),
                    job(12, collector.AGGREGATE, "queued", None),
                ]
            )
            other = REPO | {"id": 19, "full_name": "other/root"}
            foreign["runs"][0]["run"].update(repository=other, head_repository=other)
            _, foreign_jobs = collector.cached_jobs(foreign, ROUTES)
            collector.add_local_facts(foreign_jobs[11], resources[11], {0: "free"})
            self.assertNotIn("teardown", foreign_jobs[11])
            wrong_attempt = dict(rows[11], attempt=2)
            wrong_attempt.pop("teardown")
            collector.add_local_facts(wrong_attempt, resources[11], {0: "free"})
            self.assertNotIn("teardown", wrong_attempt)
            drifted = witness("stop", monotonic_us=10, start_digest="0" * 64)
            with self.assertRaisesRegex(SnapshotError, "witness chain"):
                collector.match_witness(
                    rows[11], RESOURCE, 0, GENERATION, before, drifted
                )
            with self.assertRaisesRegex(SnapshotError, "ledger identity"):
                collector.ledger_snapshot(path, {"ledger": {"fleet.sqlite": []}}, rows)

    @unittest.skipUnless(find_spec("cryptography"), "Cryptography absent")
    def test_detached_release_signature_and_independent_witness(self) -> None:
        api = importlib.import_module(
            "cryptography.hazmat.primitives.asymmetric.ed25519"
        )
        private = api.Ed25519PrivateKey.from_private_bytes(b"\x01" * 32)
        raw = collector.canonical(
            {
                "host": "kali-strix1",
                "owner": 329000935,
                "slots": [0, 1, 2, 3],
                "release": "synthetic",
                "epoch": 4,
            }
        )
        selector = collector.canonical(
            {
                "release": "synthetic",
                "epoch": 4,
                "digest": hashlib.sha256(raw).hexdigest(),
                "public": private.public_key().public_bytes_raw().hex(),
            }
        )
        sig = private.sign(collector.PREFIX + raw)
        self.assertEqual(
            collector.match_selector(selector, raw, sig, selector)["epoch"], 4
        )
        with self.assertRaisesRegex(SnapshotError, "witness"):
            collector.match_selector(selector, raw, sig, b"{}\n")
        with self.assertRaisesRegex(SnapshotError, "signature"):
            collector.match_selector(selector, raw, b"0" * 64, selector)

    def test_transient_absent_unit_requires_independent_cgroup_absence(self) -> None:
        name = "runspindle-vm-2.service"
        rows = {
            "Id": name,
            "LoadState": "not-found",
            "ActiveState": "inactive",
            "SubState": "dead",
            "MainPID": "0",
            "ControlPID": "0",
            "ControlGroup": "",
            "NRestarts": "0",
            "InvocationID": "",
        }
        self.assertEqual(collector.unit_state(rows, name, False), "free")
        self.assertEqual(collector.unit_state(rows, name, True), "quarantined")
        self.assertEqual(
            collector.unit_state(rows | {"MainPID": "100"}, name, False),
            "quarantined",
        )
        with self.assertRaises(SnapshotError):
            collector.unit_state(rows, "runspindle-vm-1.service", False)

    def test_no_mutation_on_export_failure_and_wrong_host(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            cache_file, output = root / "cache.json", root / "queue-snapshot-v1.json"
            cache_file.write_text("{}")
            output.write_text("previous")
            with (
                patch.object(collector, "collect", return_value={}),
                patch.object(collector, "snapshot", return_value={}),
                patch.object(os, "replace", side_effect=PermissionError),
                patch.object(
                    sys, "argv", ["collect", str(cache_file), "--output", str(output)]
                ),
                redirect_stderr(StringIO()),
            ):
                self.assertEqual(collector.main(), 2)
            self.assertEqual(output.read_text(), "previous")
            self.assertEqual(
                sorted(x.name for x in root.iterdir()), [cache_file.name, output.name]
            )
            if socket.gethostname().split(".")[0] != "kali-strix1":
                p = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        "-m",
                        "tools.runner_fleet.queue_collect",
                        str(cache_file),
                        "--output",
                        str(output),
                    ],
                    capture_output=True,
                )
                self.assertEqual(p.returncode, 2)
                self.assertIn(b"wrong host", p.stderr)
                self.assertEqual(output.read_text(), "previous")
