"""Offline contract fixtures only; no live authorization or GitHub dispatch."""
import base64
from collections import Counter
import copy
from dataclasses import asdict, replace
from hashlib import sha1, sha256
import unittest

from tools.core_custody_epoch4.core_retry_evidence import EvidenceRejected, canonical
from tools.core_custody_epoch4.core_retry_observer_v1 import (
    CORE, GRANT_AUDIENCE, GRANT_HOST, GRANT_KIND, PARTITIONS, WORKFLOW, RetryObserver,
)
from tools.core_custody_epoch4.core_retry_hooks_v1 import ClosedRetryHooks
import test_core_retry_evidence as fixture


def blob(path, body):
    header = f"blob {len(body)}\x00".encode()
    return {"path": path, "sha": sha1(header + body, usedforsecurity=False).hexdigest(),
            "type": "file", "encoding": "base64", "size": len(body),
            "content": base64.encodebytes(body).decode("ascii")}


class Cases(unittest.TestCase):
    def setUp(self):
        self.f = fixture.RetryEvidenceTests()
        self.f.setUp()
        self.calls = Counter()
        self.job = {"repository": CORE, "id": self.f.base["chosen_job_id"]}
        self.contents = {WORKFLOW: blob(WORKFLOW, b"original workflow"),
                         PARTITIONS: blob(PARTITIONS, b"partition definitions")}
        self.scope = replace(self.f.scope, workflow_blob=self.contents[WORKFLOW]["sha"],
                             partition_blob=self.contents[PARTITIONS]["sha"], expires_unix=2000)
        self.body = canonical({"kind": GRANT_KIND, "version": 1, "audience": GRANT_AUDIENCE,
                               "host": GRANT_HOST, "scope": asdict(self.scope)})
        self.anchor = sha256(self.body).hexdigest()
        self.run = self.f.base["run"] | {"updated_at": "2026-12-11T19:00:00Z"}
        self.rows = [r | {"started_at": None, "completed_at": None, "head_branch": self.scope.branch}
                     for r in self.f.base["job_rows"]]
        self.now = 500
        self.end_rows = []
        self.clock_reads = Counter()
        self.custody = self.f.base["custody"]
        self.signature = lambda b: b == self.body  # explicit fixture, never a production verifier
        self.prefix = f"/repos/{CORE}"
        self.current = f"{self.prefix}/actions/runs/{self.scope.run_id}"
        self.attempt = f"{self.current}/attempts/{self.scope.attempt}"

    def mock_get(self, method, path):
        self.assertEqual("GET", method)
        self.calls[path] += 1
        if path in (self.current, self.attempt):
            return copy.deepcopy(self.run)
        if path.startswith(f"{self.prefix}/contents/"):
            name, ref = path.removeprefix(f"{self.prefix}/contents/").split("?ref=")
            self.assertEqual(self.scope.head, ref)
            return copy.deepcopy(self.contents[name])
        first = self.attempt + "/jobs?per_page=100&page=1"
        end = self.attempt + "/jobs?per_page=100&page=2"
        self.assertIn(path, (first, end))
        return {"total_count": len(self.rows), "jobs": copy.deepcopy(self.rows if path == first else self.end_rows)}

    def observer(self, **opts):
        args = {"read_authority": lambda: self.body, "verify_signature": self.signature,
                "detached_digest": self.anchor, "read_github": self.mock_get,
                "now": lambda: self.now, "read_custody": lambda *_: self.custody,
                "read_teardown": lambda *_: "e" * 64}
        return RetryObserver(**(args | opts))

    def assert_denied(self, **opts):
        with self.assertRaises(EvidenceRejected):
            self.observer(**opts)(object(), self.job)

    def test_complete_bounded_observation(self):
        good = self.observer()(object(), self.job)
        self.assertEqual(self.anchor, good.grant_sha256)
        self.assertEqual(self.scope, good.scope)
        self.assertEqual(2, self.calls[self.current])
        self.assertEqual(2, self.calls[self.attempt + "/jobs?per_page=100&page=2"])
        self.assertEqual(11, len(good.snapshot["job_rows"]))

    def test_no_scope_no_signature_no_observation(self):
        self.assert_denied(read_authority=lambda: None)
        self.assert_denied(verify_signature=None)
        self.assert_denied(verify_signature=lambda _: False)
        self.assert_denied(detached_digest="a" * 64)
        self.assertEqual(Counter(), self.calls)

    def test_expired_signed_scope(self):
        self.now = self.scope.expires_unix
        self.assert_denied()
        self.assertEqual(Counter(), self.calls)

    def test_audience_host_and_minimum_execution_lifetime(self):
        for field, value in (("audience", "other"), ("host", "other")):
            doc = {"kind": GRANT_KIND, "version": 1, "audience": GRANT_AUDIENCE,
                   "host": GRANT_HOST, "scope": asdict(self.scope)}
            doc[field] = value
            raw = canonical(doc)
            self.assert_denied(read_authority=lambda raw=raw: raw,
                               detached_digest=sha256(raw).hexdigest(),
                               verify_signature=lambda candidate, raw=raw: candidate == raw)
        self.scope = replace(self.scope, expires_unix=self.now + 899)
        self.body = canonical({"kind": GRANT_KIND, "version": 1, "audience": GRANT_AUDIENCE,
                               "host": GRANT_HOST, "scope": asdict(self.scope)})
        self.anchor = sha256(self.body).hexdigest()
        self.signature = lambda candidate: candidate == self.body
        self.assert_denied()
        self.assertEqual(Counter(), self.calls)

    def test_old_sealed_e4_scope_cannot_authorize_new_route(self):
        old = canonical({"kind": "sealed-private-worker-readback", "version": 1, "pins": {},
                         "activation": "{}"})
        self.assert_denied(read_authority=lambda: old, detached_digest=sha256(old).hexdigest(),
                           verify_signature=lambda _: True)
        self.assertEqual(Counter(), self.calls)

    def test_latest_run_must_be_same_attempt(self):
        def different(method, path):
            row = self.mock_get(method, path)
            if path == self.current:
                row["run_attempt"] += 1
            return row
        self.assert_denied(read_github=different)

    def test_actor_and_attempt_labels_and_custody(self):
        toggles = [(self.run, "triggering_actor", {"id": 99}),
                   (self.rows[0], "run_attempt", 1),
                   (self.rows[0], "labels", ["strix"]),
                   (self.custody, "active_selector", "0"*64)]
        for obj, key, value in toggles:
            with self.subTest(key=key):
                old, obj[key] = obj[key], value
                self.assert_denied()
                obj[key] = old

    def test_blob_body_and_pin_validated(self):
        saved = copy.deepcopy(self.contents)
        self.contents[PARTITIONS]["content"] = blob(PARTITIONS, b"X"*self.contents[PARTITIONS]["size"])["content"]
        self.assert_denied()
        self.contents = saved
        self.contents[WORKFLOW]["sha"] = "0"*40
        self.assert_denied()

    def test_partial_and_changed_pages_rejected(self):
        def partial(method, path):
            row = self.mock_get(method, path)
            if path.endswith("page=1"):
                row["jobs"].pop()
            return row
        self.assert_denied(read_github=partial)
        self.end_rows = [self.rows[0]]
        self.assert_denied()
        self.end_rows = []

    def test_roster_change_between_complete_observations(self):
        self.calls.clear()
        def changing(method, path):
            row = self.mock_get(method, path)
            if path.endswith("page=1") and self.calls[path] == 2:
                row["jobs"][0]["runner_name"] = "busy"
            return row
        self.assert_denied(read_github=changing)

    def test_expired_observation_and_missing_teardown(self):
        def clock():
            self.clock_reads["clock"] += 1
            return 501 if self.clock_reads["clock"] == 1 else 532
        self.assert_denied(now=clock)
        self.rows[0].update(status="completed", conclusion="success", runner_id=14)
        self.assert_denied(read_teardown=lambda *_: None)

    def test_no_alternate_route_or_shared_sources(self):
        obs = self.observer()
        with self.assertRaises(EvidenceRejected):
            ClosedRetryHooks(obs, obs)._gate()
        with self.assertRaises(EvidenceRejected):
            ClosedRetryHooks(obs, obs).worker_preview(object(), self.job)
        with self.assertRaises(EvidenceRejected):
            ClosedRetryHooks(obs, obs).reservation_in_state(object(), self.job, None)
