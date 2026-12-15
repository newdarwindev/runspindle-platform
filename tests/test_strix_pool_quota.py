"""Bounded Actions traffic and evidence of an interrupted pre-listener attempt."""

import time
import unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace as Obj

from tools import strix_pilot as p
from tools.strix_ordinary import pool_quota as q, pool_recovery as recovery, pool_slots, proof
from tools.strix_ordinary import release as rel


def endpoint(reset, remaining):
    return {"x-ratelimit-reset": str(reset), "x-ratelimit-remaining": str(remaining)}


class PoolQuotaTests(unittest.TestCase):
    def setUp(self):
        self.budget = q.Budget(p.get_context("fork"), Mock())
        self.reset = int(time.time()) + 120

    def test_separate_endpoints_and_late_responses_cannot_erase_the_lower_reserve(self):
        self.budget.observe(endpoint(self.reset, 490), 200, False)
        self.budget.observe(endpoint(self.reset + 900, 4200), 200, False)
        self.budget.observe(endpoint(self.reset + 1, 4800), 200, False)
        self.assertGreater(self.budget.delay(500), 110)
        self.assertLess(self.budget.delay(500), 135)
        self.assertEqual(self.budget.delay(0), 0)
        with patch.object(p, "POOL_BUDGET", self.budget), patch.object(p, "api") as api:
            self.assertGreater(p.github_rate_limit_delay(0, reserve=900), 100)
            api.assert_not_called()
        with patch.object(q.time, "time", return_value=self.reset + 9):
            self.assertEqual(self.budget.delay(500), 0)

    def test_worker_quota_exhaustion_pauses_its_parent_and_siblings(self):
        child = p.get_context("fork").Process(
            target=self.budget.observe, args=(endpoint(self.reset, 0), 403, True)
        )
        child.start()
        child.join(4)
        self.assertEqual(child.exitcode, 0)
        with self.assertRaises(p.GitHubRateLimited):
            self.budget.before()
        with patch.object(q.time, "time", return_value=self.reset + 7):
            self.budget.before()

    def test_secondary_limit_honors_header_no_replay_of_mutations(self):
        output = "HTTP/2.0 403 Forbidden\nRetry-After: 110\n\n{}"
        answer = Obj(stdout=output, stderr="", returncode=1)
        with (
            patch.object(p, "POOL_BUDGET", self.budget),
            patch.object(p.subprocess, "run", return_value=answer) as call,
        ):
            for method in ("POST", "GET", "DELETE"):
                with self.assertRaises(p.GitHubRateLimited):
                    p.api(method, "/repos/newdarwindev/runspindle/actions/runners")
        self.assertEqual(call.call_count, 1)
        self.assertGreaterEqual(self.budget.delay(0), 110)
        self.assertFalse(self.budget.local)

    def test_304_reuses_only_same_get_after_live_revalidation(self):
        path = "/repos/newdarwindev/runspindle/branches/main"
        one = Obj(stdout='HTTP/2.0 200 OK\nETag: "tag"\n\n{"protected":true}', returncode=0)
        same = Obj(stdout="HTTP/2.0 304 Not Modified\n\n", returncode=0)
        bad = Obj(stdout='HTTP/2.0 200 OK\nETag: "changed"\n\n{"protected":false}', returncode=0)
        with (
            patch.object(p, "POOL_BUDGET", self.budget),
            patch.object(self.budget, "before"),
            patch.object(p.subprocess, "run", side_effect=[one, same, bad, same]) as call,
        ):
            p.api("GET", path)["protected"] = False
            self.assertTrue(p.api("GET", path)["protected"])
            self.assertIn('If-None-Match: "tag"', call.call_args.args[0])
            self.assertFalse(p.api("GET", path)["protected"])
            with self.assertRaises(ValueError):
                p.api("GET", path + "/protection")
            self.assertEqual(call.call_count, 4)

    def test_mutations_and_registration_are_never_cached(self):
        response = Obj(returncode=0, stdout='HTTP/2.0 201 Created\nETag: "anything"\n\n{"example":1}')
        with (
            patch.object(p, "POOL_BUDGET", self.budget),
            patch.object(p.subprocess, "run", return_value=response),
        ):
            self.assertEqual(
                p.api("POST", "/repos/newdarwindev/runspindle/actions/runners/registration-token"),
                dict(example=1),
            )
        self.assertFalse(self.budget.local)


class RecoveryTests(unittest.TestCase):
    def test_failed_or_assigned_job_does_not_qualify(self):
        c = dict(id=90, run_id=5, head_sha="a" * 40, attempt=2, name="quality", label="direct-5-2")
        j = dict(
            id=90,
            run_id=5,
            head_sha="a" * 40,
            run_attempt=2,
            name="quality",
            labels=[c["label"]],
            status="queued",
            conclusion=None,
            completed_at=None,
            runner_id=0,
            runner_name="",
            steps=[],
        )
        recovery.unassigned(j, c)
        for change in (
            dict(id=91),
            dict(run_id=6),
            dict(run_attempt=3),
            dict(head_sha="b" * 40),
            dict(name="other"),
            dict(labels=["generic"]),
            dict(status="in_progress"),
            dict(conclusion="failure"),
            dict(runner_id=3),
            dict(runner_name="runner"),
            dict(steps=[{}]),
            dict(completed_at="earlier"),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                recovery.unassigned(j | change, c)

    def test_interrupted_registration_is_never_an_execution_receipt(self):
        report = dict(
            error="GitHubRateLimited",
            vm_start={},
            vm_stop=dict(invocation="q"),
            cleanup="uncertain",
            cleanup_outcome=dict(
                status="uncertain", steps=recovery.STEPS | dict(runner_registration_removal="uncertain")
            ),
            cleanup_errors=["runner cleanup: GitHubRateLimited"],
        )
        d = dict(pilot_result=report, guest_pins={}, serial_claim=dict(generation="g"))
        row = dict(id="guest", runner_name="name", requested_job=100, details=d)
        self.assertTrue(recovery.pending(row))
        self.assertFalse(proof.registration_pending(row))
        self.assertFalse(proof.cleanup_verified(row))
        d["prelistener_recovery"] = recovery.recovery(row)
        self.assertTrue(proof.cleanup_verified(row))
        self.assertFalse(proof.registration_pending(row))
        for change in (
            dict(runner_id=34),
            dict(job_observation={}),
            dict(pilot_result=report | dict(job={})),
            dict(pilot_result=report | dict(error="ValueError")),
            dict(pilot_result=report | dict(cleanup_errors=["guest stop: ValueError"])),
        ):
            self.assertFalse(recovery.pending(row | dict(details=d | change)))
        report["vm_stop"]["invocation"] = "alien"
        self.assertFalse(proof.cleanup_verified(row))

    def test_wave_receipt_checked_on_each_use_and_matches_only_the_exact_production_image(self):
        book = pool_slots.Book(p.get_context("fork"), "a" * 32)
        path = p.ROOT_VALIDATION_IMAGE
        with self.assertRaises(ValueError):
            book.image(path, rel.IMAGE)
        cls = p.fleet_backend.VerifiedImageReceipt
        package = dict(pool={"continuous": True}, image=rel.IMAGE, pins={"sha256": rel.IMAGE})
        receipt = cls(path, rel.IMAGE, (1, 2, 3, 4, 5, 0, 7, 1))
        with (
            patch.object(rel, "verify", return_value=package),
            patch.object(cls, "verify", return_value=receipt) as full,
            patch.object(cls, "check_identity") as check,
        ):
            book.seal(package)
            self.assertIs(book.image(path, rel.IMAGE), receipt)
            full.assert_called_once_with(path, rel.IMAGE)
            self.assertEqual(check.call_count, 2)
            with self.assertRaises(ValueError):
                book.image(path, "a" * 64)
            with self.assertRaises(ValueError):
                book.image(path.parent / "other", rel.IMAGE)
            check.side_effect = ValueError("identity drift")
            with self.assertRaises(ValueError):
                book.image(path, rel.IMAGE)
