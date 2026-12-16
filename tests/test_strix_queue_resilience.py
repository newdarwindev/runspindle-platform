"""Exercise the watcher across changing and unavailable inventories, without networking."""

import time
from contextlib import nullcontext
from threading import Event
from typing import Any
from unittest import TestCase
from unittest.mock import Mock, patch

from tools.runner_fleet.github_jobs import Route
from tools.strix_ordinary import cohort, inbox
from tools.strix_ordinary import supervisor as sw
from tools.strix_ordinary.pool_stream import Run, Stream
from tools.strix_ordinary.release import OWNER

HEAD = "a" * 40
CORE = Route(cohort.CORE, 1456479093, 417698608, "1" * 40)
HOST = Route("newdarwindev/runspindle-host", 1456479612, 417698603, "2" * 40)
PACKAGE = {
    "slots": [0],
    "pins": {},
    "repos": {
        r.repository: dict(repository_id=r.repository_id, workflow_id=r.workflow_id)
        for r in [CORE, HOST]
    },
}


def run(
    route: Route = CORE, run_id: int = 11, head: str = HEAD, status: str = "queued"
) -> dict[str, Any]:
    return dict(
        id=run_id,
        event="push",
        head_branch="ci/test",
        head_sha=head,
        status=status,
        workflow_id=route.workflow_id,
        run_attempt=1,
    )


def listing(*rows):
    return {"total_count": len(rows), "workflow_runs": list(rows)}


def part(name, result=None):
    return dict(
        name="validation / " + name,
        status="queued" if result is None else "completed",
        conclusion=result,
        runner_id=200 if result and result != "skipped" else 0,
        runner_name="runner" if result and result != "skipped" else "",
    )


class InboundTests(TestCase):
    def setUp(self):
        self.clock = 0
        self.log = Mock()
        self.pulls = Mock(return_value=("b" * 40, []))

    def reader(self, read):
        return inbox.Inbox(
            [CORE, HOST],
            PACKAGE,
            self.log,
            read=read,
            pulls=self.pulls,
            clock=lambda: self.clock,
        )

    def test_recent_empty_but_deep_contains_work_and_rotates(self):
        def read(path, tag):
            if "status=queued" in path:
                if CORE.repository in path:
                    return listing(run(CORE, 14), run(CORE, 13)), '"a"'
                return listing(run(HOST, 9)), '"b"'
            return listing(), '"empty"'

        box = self.reader(read)
        box.sample()
        self.assertEqual([r.run for r in box.available(0, {})], [13, 14, 9])
        self.assertEqual([r.run for r in box.available(1, {(0, 13): 50})], [9, 14])
        self.clock = 51
        self.assertEqual([r.run for r in box.available(0, {(0, 13): 50})], [13, 14, 9])

    def test_short_status_page_does_not_hide_the_next_status_and_is_refetched(self):
        reads = []

        def read(path, tag):
            if CORE.repository in path and "status=queued" in path:
                reads.append(tag)
                if not self.clock:
                    return dict(total_count=1, workflow_runs=[]), '"short"'
                return listing(run(CORE, 16)), '"ok"'
            if CORE.repository in path and "status=in_progress" in path:
                return listing(run(CORE, 19, status="in_progress")), None
            return listing(), None

        box = self.reader(read)
        box.sample()
        self.assertIn((CORE.repository, "queued", "ValueError"), box.failures)
        self.assertEqual([h.run for h in box.queue], [19])
        self.clock = 55
        box.sample()
        self.assertEqual(reads, [None, None])
        self.assertEqual([h.run for h in box.queue], [16, 19])
        self.assertFalse(box.failures)

    def test_older_active_run_is_revalidated_between_deep_scans(self):
        def read(path, tag):
            if CORE.repository in path:
                if "per_page=50" in path:
                    return dict(
                        total_count=93,
                        workflow_runs=[
                            run(CORE, n + 100, status="completed") for n in range(50)
                        ],
                    ), None
                if "status=queued" in path and self.clock < 100:
                    return listing(run(CORE, 6)), None
            return listing(), None

        box = self.reader(read)
        for self.clock in [0, 55, 110]:
            box.sample()
            self.assertEqual(
                [h.run for h in box.queue], [6] if self.clock < 100 else []
            )

    def test_conditionals_revalidate_and_supersede_old_queue(self):
        def read(path, tag):
            if self.clock == 0:
                return (
                    listing(run()) if CORE.repository in path else listing()
                ), '"old"'
            if self.clock < 100:
                return None, tag
            return (
                listing(run(CORE, 15, "d" * 40))
                if CORE.repository in path
                else listing()
            ), '"changed"'

        box = self.reader(read)
        box.sample()
        self.assertEqual(len(box.queue), 1)
        self.assertFalse(box.sample())
        self.clock = 55
        box.sample()
        self.assertEqual(box.queue[0].run, 11)
        self.clock = 120
        box.sample()
        self.assertEqual([(x.run, x.head) for x in box.queue], [(15, "d" * 40)])
        self.assertEqual(
            len([x for x in self.log.call_args_list if x.args[0] == "queue_change"]), 2
        )

    def test_invalidated_or_missing_response_never_supplies_a_job(self):
        for payload in (
            None,
            {},
            dict(workflow_runs=[run()], total_count=0),
            listing(run(head="bad")),
        ):
            box = self.reader(lambda path, tag: (payload, tag))
            box.sample()
            self.assertTrue(box.failures)
            self.assertEqual(box.queue, [])

    def test_failing_repository_does_not_consume_next_repository(self):
        def read(path, tag):
            if CORE.repository in path and not self.clock:
                raise TimeoutError("payload must not be logged")
            return (
                listing(run(HOST, 15)) if HOST.repository in path else listing()
            ), None

        box = self.reader(read)
        box.sample()
        self.assertEqual([h.run for h in box.queue], [15])
        self.assertTrue(box.failures)
        self.assertNotIn("payload must not be logged", str(self.log.mock_calls))
        self.clock = 60
        box.sample()
        self.assertEqual(box.failures, set())
        self.assertIn("read_restored", [c.args[0] for c in self.log.call_args_list])

    def test_pr_transition_and_new_head_seen_with_empty_action_queue(self):
        box = self.reader(lambda *_: (listing(), None))
        self.pulls.side_effect = lambda route: (
            "b" * 40,
            [
                dict(
                    number=4,
                    isDraft=self.clock == 0,
                    headRefOid=HEAD if self.clock < 105 else "f" * 40,
                )
            ]
            if route == CORE
            else [],
        )
        with patch.object(
            inbox.pr,
            "eligible",
            side_effect=lambda _, row, *a, **kw: not row["isDraft"],
        ):
            box.sample()
            self.assertFalse(box.heads)
            self.clock = 51
            box.sample()
            self.assertEqual(box.heads[0][1]["headRefOid"], HEAD)
            self.clock = 107
            box.sample()
            self.assertEqual(box.heads[0][1]["headRefOid"], "f" * 40)
        self.assertEqual(
            [
                x.kwargs["draft"]
                for x in self.log.call_args_list
                if x.args[0] == "pr_changed"
            ],
            [False, False],
        )


class ProgressTests(TestCase):
    def setUp(self):
        self.output = patch.object(sw, "log").start()
        self.addCleanup(patch.stopall)
        with patch.object(sw.pilot, "load_routes", return_value=[CORE, HOST]):
            self.dispatch = sw.Coordinator(PACKAGE, Event())
        self.stopping = Mock(spec=Event)
        self.dispatch.stopping = self.stopping
        self.stopping.is_set.return_value = False
        self.dispatch.inbox.queue = [
            inbox.Hint(0, 11, 1, HEAD, "queued"),
            inbox.Hint(1, 12, 1, HEAD, "queued"),
        ]
        self.state = Mock()
        self.state.active.return_value = []

    def test_bad_run_leaves_independent_run_eligible(self):
        self.dispatch.progress = Mock()
        with patch.object(
            sw, "api", side_effect=[sw.pilot.GitHubRejected("GET", 404), run(HOST, 12)]
        ):
            self.dispatch.poll(self.state)
        self.dispatch.progress.assert_called_once_with(self.state, HOST, run(HOST, 12))
        self.assertIn((0, 11), self.dispatch.held)

    def test_superseded_auxiliary_uses_no_worker_and_does_not_block_next_repo(self):
        from tools.runner_fleet.github_jobs import (
            PLATFORM,
            PLATFORM_CI_BLOB,
            PLATFORM_CI_WORKFLOW,
        )

        aux = Route(PLATFORM, 1456482803, PLATFORM_CI_WORKFLOW, PLATFORM_CI_BLOB)
        self.dispatch.routes = [aux, HOST]
        self.dispatch.dispatch_ready = Mock()
        self.dispatch.progress = Mock()
        attempt = Mock(attempt=1, sha=HEAD, workflow_blob=PLATFORM_CI_BLOB)
        main = run(aux) | dict(
            event="workflow_run",
            head_branch="main",
            actor={"id": sw.OWNER},
            triggering_actor={"id": sw.OWNER},
        )
        with (
            patch.object(sw, "api", side_effect=[main, run(HOST, 12)]),
            patch.object(sw, "queued_jobs", return_value=(attempt, [{"id": 1}])),
            patch.object(cohort.pr, "get_ref", return_value="b" * 40) as read,
        ):
            self.dispatch.poll(self.state)
        read.assert_called_once()
        self.dispatch.dispatch_ready.assert_not_called()
        self.dispatch.progress.assert_called_once_with(self.state, HOST, run(HOST, 12))
        self.assertIn((0, 11), self.dispatch.held)

    def test_current_auxiliary_is_checked_before_dispatch(self):
        from tools.runner_fleet.github_jobs import (
            PLATFORM,
            PLATFORM_CI_BLOB,
            PLATFORM_CI_WORKFLOW,
        )

        aux = Route(PLATFORM, 1456482803, PLATFORM_CI_WORKFLOW, PLATFORM_CI_BLOB)
        self.dispatch.routes = [aux, HOST]
        self.dispatch.dispatch_ready = Mock()
        attempt = Mock(attempt=1, sha=HEAD, workflow_blob=PLATFORM_CI_BLOB)
        main = run(aux) | dict(
            event="workflow_run",
            head_branch="main",
            actor={"id": sw.OWNER},
            triggering_actor={"id": sw.OWNER},
        )
        with (
            patch.object(sw, "api", return_value=main),
            patch.object(sw, "queued_jobs", return_value=(attempt, [{"id": 1}])),
            patch.object(cohort.pr, "get_ref", return_value=HEAD) as read,
        ):
            self.dispatch.poll(self.state)
        read.assert_called_once()
        self.dispatch.dispatch_ready.assert_called_once_with(
            self.state, aux, [{"id": 1}], PLATFORM_CI_BLOB
        )

    def test_unsafe_capacity_still_blocks_after_failure(self):
        self.state.active.return_value = [{"phase": "uncertain"}]
        self.dispatch.progress = Mock()
        with patch.object(
            sw, "api", side_effect=ValueError("invalid response")
        ) as read:
            with self.assertRaises(ValueError):
                self.dispatch.poll(self.state)
            read.assert_called_once()
        self.dispatch.progress.assert_not_called()

    def test_loop_survives_multiple_failures_with_backoff(self):
        self.stopping.is_set.side_effect = [False] * 6 + [True]
        self.dispatch.tick = Mock(
            side_effect=[
                ValueError(),
                TimeoutError(),
                RuntimeError(),
                None,
                TypeError(),
                None,
            ]
        )
        self.dispatch.loop(self.state)
        self.assertEqual(self.dispatch.tick.call_count, 6)
        self.assertEqual(
            [c.args[0] for c in self.stopping.wait.call_args_list], [2, 4, 8, 2]
        )

    def test_pending_write_timeout_cannot_starve_another_repository(self):
        self.dispatch.pending = (CORE, 91, HEAD, 0)
        self.dispatch.inbox.heads = [
            (
                CORE,
                dict(
                    number=91,
                    headRefOid=HEAD,
                    baseRefOid="c" * 40,
                    autoMergeRequest=None,
                ),
            )
        ]
        self.dispatch.inbox.queue = self.dispatch.inbox.queue[1:]
        self.dispatch.submit = Mock(side_effect=AssertionError("replayed a write"))
        self.dispatch.published = Mock(return_value=None)
        self.dispatch.progress = Mock()
        with (
            patch.object(sw.time, "monotonic", return_value=125),
            patch.object(sw, "api", return_value=run(HOST, 12)),
        ):
            self.dispatch.poll(self.state)
        self.assertIsNone(self.dispatch.pending)
        self.dispatch.submit.assert_not_called()
        self.dispatch.published.assert_called_once_with(CORE, 91, HEAD)
        self.dispatch.progress.assert_called_once_with(self.state, HOST, run(HOST, 12))
        self.assertTrue(self.dispatch.recheck)

    def test_acknowledged_publish_only_matches_one_exact_observed_run(self):
        branch = sw.pr.branch_for(91, HEAD)
        intent = dict(number=91, head=HEAD, branch=branch)
        actual = run() | dict(
            head_branch=branch,
            actor={"id": sw.OWNER},
            triggering_actor={"id": sw.OWNER},
            repository={"id": CORE.repository_id},
            head_repository={"id": CORE.repository_id},
        )
        with (
            patch.object(sw.pr, "publish") as create,
            patch.object(sw.pr, "intent_for", return_value=intent) as receipt,
            patch.object(sw.pr, "existing", return_value=[actual]) as results,
        ):
            self.assertEqual(actual, self.dispatch.published(CORE, 91, HEAD))
            for changed in (
                [actual, actual],
                [actual | dict(run_attempt=2)],
                [actual | dict(workflow_id=99)],
                [actual | dict(head_repository={"id": 10})],
                [actual | dict(triggering_actor={"id": 12})],
            ):
                results.return_value = changed
                with self.assertRaises(ValueError):
                    self.dispatch.published(CORE, 91, HEAD)
            results.return_value = [actual | dict(head_branch="ci/other")]
            self.assertIsNone(self.dispatch.published(CORE, 91, HEAD))
            receipt.return_value = None
            with self.assertRaises(ValueError):
                self.dispatch.published(CORE, 91, HEAD)
            create.assert_not_called()

    def test_completed_failure_keeps_other_work_visible(self):
        self.dispatch.follow = CORE, 11
        self.dispatch.progress = Mock()
        failed = run(status="completed") | dict(conclusion="failure")
        with patch.object(sw, "api", return_value=failed):
            self.dispatch.poll(self.state)
        self.assertIsNone(self.dispatch.follow)
        self.dispatch.progress.assert_not_called()
        self.assertEqual(self.output.call_args.args[0], "failed_run")

    def test_retry_on_future_iteration_after_rate_limit(self):
        self.stopping.is_set.side_effect = [False, False, True]
        self.dispatch.tick = Mock(side_effect=[sw.pilot.GitHubRateLimited(), None])
        with patch.object(sw.pilot, "github_rate_limit_delay", return_value=5000):
            self.dispatch.loop(self.state)
        self.stopping.wait.assert_called_once_with(300)
        self.assertEqual(self.dispatch.tick.call_count, 2)


class QueueTurnTests(TestCase):
    """One coordinator, with only the dispatch boundary and GitHub replaced."""

    def setUp(self) -> None:
        from tools.runner_fleet.github_jobs import (
            PLATFORM,
            PLATFORM_CI_BLOB,
            PLATFORM_CI_WORKFLOW,
            STATUSLINE,
            STATUSLINE_REPOSITORY_ID,
            STATUSLINE_WORKFLOW_BLOB,
            STATUSLINE_WORKFLOW_ID,
        )

        self.aux = Route(PLATFORM, 1456482803, PLATFORM_CI_WORKFLOW, PLATFORM_CI_BLOB)
        self.other = Route(
            STATUSLINE,
            STATUSLINE_REPOSITORY_ID,
            STATUSLINE_WORKFLOW_ID,
            STATUSLINE_WORKFLOW_BLOB,
        )
        routes = [CORE, HOST, self.aux, self.other]
        package = PACKAGE | {
            "slots": list(range(4)),
            "pool": {"continuous": {"slots": 4}},
        }
        with patch(
            "tools.strix_ordinary.supervisor.pilot.load_routes", return_value=routes
        ):
            self.c = sw.Coordinator(package, Event())
        self.c.core_done = self.c.tether_done = True
        self.state = Mock()
        self.state.active.return_value = []
        self.c.inbox.queue = [
            inbox.Hint(i, n, 1, HEAD, "queued")
            for i, n in [(0, 11), (1, 12), (2, 13), (3, 14)]
        ]
        self.c.cursor = 2
        self.sent = self.enterContext(
            patch("tools.strix_ordinary.pool_dispatch.dispatch")
        )
        self.enterContext(patch.object(sw, "log"))

    def finish(self, route: Route) -> None:
        self.c.dispatch_ready(self.state, route, [{"id": 1}], route.workflow_blob)

    def test_direct_completion_gives_waiting_pool_a_turn(self) -> None:
        main = run(self.aux, 13) | dict(
            event="workflow_run",
            head_branch="main",
            actor={"id": OWNER},
            triggering_actor={"id": OWNER},
        )
        attempt = Mock(attempt=1, sha=HEAD, workflow_blob=self.aux.workflow_blob)
        with (
            patch.object(sw, "api", side_effect=[main, run(CORE)]) as read,
            patch.object(
                sw, "queued_jobs", return_value=(attempt, [{"id": 1}])
            ) as direct,
            patch("tools.strix_ordinary.submission.get_ref", return_value=HEAD),
            patch.object(self.c, "progress") as validate,
        ):
            self.c.poll(self.state)
            self.sent.assert_called_once()
            self.assertEqual(self.sent.call_args.args[2], self.aux)
            self.c.poll(self.state)
            validate.assert_called_once_with(self.state, CORE, run(CORE))
            direct.assert_called_once()
            self.assertEqual(read.call_count, 2)

    def test_each_queue_rotates_and_retains_fifo_within_a_route(self) -> None:
        self.c.inbox.queue.insert(0, inbox.Hint(0, 15, 1, HEAD, "pending"))
        for route, expected in [
            (self.aux, [11, 15, 12, 14, 13]),
            (CORE, [14, 13, 12, 11, 15]),
            (self.other, [12, 11, 15, 13, 14]),
            (HOST, [13, 14, 11, 15, 12]),
        ]:
            self.finish(route)
            self.assertEqual([h.run for h in self.c.queued_hints()], expected)

    def test_holds_fall_through_without_waiting_or_replaying(self) -> None:
        self.finish(self.aux)
        self.c.held = {(0, 11): float("inf"), (1, 12): float("inf")}
        self.assertEqual([h.run for h in self.c.queued_hints()], [14, 13])
        self.c.held.clear()
        self.c.inbox.queue = self.c.inbox.queue[:2]
        self.finish(CORE)
        self.assertEqual([h.run for h in self.c.queued_hints()], [12, 11])

    def test_stale_run_is_checked_and_does_not_consume_the_turn(self) -> None:
        self.finish(self.aux)
        self.c.cursor = 3
        with (
            patch.object(sw, "api", side_effect=[run(head="f" * 40), run(HOST, 12)]),
            patch.object(sw, "queued_jobs") as direct,
            patch.object(self.c, "progress") as validate,
        ):
            self.c.poll(self.state)
            validate.assert_called_once_with(self.state, HOST, run(HOST, 12))
            direct.assert_not_called()
            self.assertIn((0, 11), self.c.held)

    def test_legacy_startup_and_unresolved_dispatch_keep_original_order(self) -> None:
        self.assertEqual([h.run for h in self.c.queued_hints()], [13, 14, 11, 12])
        self.sent.side_effect = ValueError("unverified teardown")
        with self.assertRaises(ValueError):
            self.finish(self.aux)
        self.assertEqual([h.run for h in self.c.queued_hints()], [13, 14, 11, 12])
        self.sent.side_effect = None
        self.c.package["pool"] = {}
        self.finish(self.aux)
        self.assertEqual([h.run for h in self.c.queued_hints()], [13, 14, 11, 12])

    def test_draining_dispatch_does_not_consume_a_turn(self) -> None:
        self.c.stopping.set()
        self.finish(self.aux)
        self.assertIsNone(self.c.prefer_validation)
        with patch.object(sw, "api") as read, patch.object(sw, "queued_jobs") as direct:
            self.c.poll(self.state)
            read.assert_not_called()
            direct.assert_not_called()

    def test_pr_and_follow_up_stay_ahead_of_queue_rotation(self) -> None:
        self.finish(CORE)
        self.c.turn_for_pr = True
        with (
            patch.object(self.c, "next_pr", return_value=True) as submit,
            patch.object(sw, "api", return_value=run(HOST, 12)) as read,
            patch.object(sw, "queued_jobs") as direct,
            patch.object(self.c, "progress") as validate,
        ):
            self.c.poll(self.state)
            submit.assert_called_once_with(self.state)
            read.assert_not_called()
            self.c.follow = (HOST, 12)
            self.c.poll(self.state)
            read.assert_called_once_with(
                "GET", f"/repos/{HOST.repository}/actions/runs/12"
            )
            validate.assert_called_once_with(self.state, HOST, run(HOST, 12))
            direct.assert_not_called()


class WorkflowAttemptTests(TestCase):
    def test_rerun_attempt_is_distinct_but_bound_to_the_original_run(self):
        route = CORE
        stream = Stream.__new__(Stream)
        stream.owner = Mock()
        stream.owner.ordinary = {route.repository: route}
        stream.package = {}
        stream.runs = {}
        stream.seen = {(71, 1)}
        stream.sent = {(route.repository, HEAD): 71}
        stream.published = {}
        stream.admitted = set()
        stream.waiting = []
        stream.book = Mock(wave="wave")
        stream.log = Mock()
        stream.composition = False
        retry = {
            "id": 700,
            "run_id": 71,
            "run_attempt": 2,
            "head_sha": HEAD,
            "name": "validation / quality",
        }
        with (
            patch("tools.strix_ordinary.pool_stream.refill.contract"),
            patch(
                "tools.strix_ordinary.pool_stream.pilot.mixed_job_memory",
                return_value=sw.pilot.STANDARD_GUEST_MEMORY_LIMIT,
            ),
        ):
            stream.add(route, [retry], "workflow")
        self.assertEqual(stream.runs[71].attempt, 2)
        self.assertIn((71, 1), stream.seen)
        self.assertIn((71, 2), stream.seen)
        self.assertEqual(stream.sent[(route.repository, HEAD)], 71)
        self.assertEqual(stream.waiting[0][1]["id"], 700)

    def test_queue_scan_retries_same_run_id_but_rejects_a_duplicate_run(self):
        route = CORE
        stream = Stream.__new__(Stream)
        stream.owner = Mock()
        stream.owner.routes = [route]
        stream.owner.ordinary = {route.repository: route}
        stream.owner.cursor = 0
        stream.owner.held = {}
        stream.owner.inbox.available.return_value = [
            inbox.Hint(0, 71, 2, HEAD, "queued")
        ]
        stream.sent = {(route.repository, HEAD): 71}
        stream.published = {}
        stream.runs = {}
        stream.seen = {(71, 1)}
        stream.workers = {}
        stream.waiting = []
        stream.rescan = 0
        stream.started = time.monotonic()
        stream.composition = False
        stream.auxiliary = Mock(return_value=None)
        stream.check = Mock()
        self.assertTrue(stream.supply(queued_only=True))
        stream.check.assert_called_once_with(route, 71, HEAD, 2)
        stream.check.reset_mock()
        stream.owner.inbox.available.return_value = [
            inbox.Hint(0, 72, 1, HEAD, "queued")
        ]
        self.assertFalse(stream.supply(queued_only=True))
        stream.check.assert_not_called()

    def test_new_attempt_waits_until_prior_attempt_resources_are_gone(self):
        route = CORE
        stream = Stream.__new__(Stream)
        stream.owner = Mock()
        stream.owner.refuse = Mock()
        stream.runs = {71: Run(route, HEAD, 1, "workflow")}
        stream.workers = {0: Mock(job={"run_id": 71})}
        stream.waiting = []
        stream.seen = set()
        stream.log = Mock()
        with patch(
            "tools.strix_ordinary.pool_stream.pilot.api",
            return_value={
                "id": 71,
                "head_sha": HEAD,
                "run_attempt": 2,
                "workflow_id": route.workflow_id,
                "status": "queued",
                "conclusion": None,
            },
        ):
            stream.check(route, 71, HEAD, 2)
        stream.owner.refuse.assert_called_once()
        self.assertIn((71, 2), stream.seen)
        self.assertIn(0, stream.workers)


class FailureTests(TestCase):
    def test_recovery_only_after_verified_physical_cleanup(self):
        steps = dict(
            guest_stop="verified",
            guest_payload_disposal="verified",
            runner_registration_removal="uncertain",
        )
        result = dict(
            cleanup="uncertain",
            cleanup_outcome=dict(status="uncertain", steps=steps),
            cleanup_errors=["runner cleanup: GitHubUnavailable"],
            job={"runner_id": 13},
            vm_stop={"invocation": "abc"},
        )
        details = dict(
            pilot_result=result, runner_id=13, serial_claim={"generation": "g"}
        )
        row = dict(
            id="x",
            slot=0,
            phase="uncertain",
            details=details,
            requested_job=89,
            runner_name="runner",
        )
        self.assertTrue(sw.proof.registration_pending(row))
        self.assertFalse(sw.proof.cleanup_verified(row))
        details["registration_recovery"] = dict(
            runner_id=13,
            runner_name="runner",
            job_id=89,
            resource="x",
            absent=True,
            generation="g",
            invocation="abc",
            original_report=sw.rel.sha(sw.rel.canonical(result)),
        )
        self.assertTrue(sw.proof.cleanup_verified(row))
        for key in ("guest_stop", "guest_payload_disposal"):
            steps[key] = "uncertain"
            self.assertFalse(sw.proof.registration_pending(row))
            self.assertFalse(sw.proof.cleanup_verified(row))
            steps[key] = "verified"
        result["cleanup_errors"] = ["runner cleanup: RuntimeError"]
        self.assertFalse(sw.proof.registration_pending(row))
        self.assertFalse(sw.proof.cleanup_verified(row))

    def test_live_or_unverified_guest_never_causes_runner_removal(self):
        state = Mock()
        state.lock.return_value = nullcontext()
        with patch.object(sw.pilot, "remove_owned_runner") as remove:
            for phase in ("registered", "starting", "cleaning", "uncertain"):
                state.active.return_value = [dict(phase=phase, slot=0, details={})]
                with self.assertRaises((ValueError, KeyError)):
                    sw.recover_registration(state, [CORE], PACKAGE)
            remove.assert_not_called()
            state.update.assert_not_called()

    def test_registered_runner_does_not_release_without_github_confirmation(self):
        state = Mock()
        state.lock.return_value = nullcontext()
        claim = dict(
            id=9,
            workflow_id=CORE.workflow_id,
            workflow=CORE.workflow_blob,
            label="label",
            generation="g",
            release=sw.rel.sha(sw.rel.canonical(PACKAGE)),
        )
        row = dict(
            id="r",
            phase="uncertain",
            slot=0,
            repository="runspindle-core",
            runner_name="runner",
            requested_job=9,
            details=dict(
                serial_claim=claim,
                runner_id=1,
                pilot_result={"vm_stop": {"owner": ["r"], "invocation": "i"}},
            ),
        )
        state.active.return_value = [row]
        with (
            patch.object(sw.rel, "verify", return_value=PACKAGE),
            patch.object(sw.rel, "observe", return_value=dict(owners=[["r"]])),
            patch.object(sw.proof, "registration_pending", return_value=True),
            patch.object(sw.proof, "ledger_row", return_value=(row, claim)),
            patch.object(sw.proof, "check_result"),
            patch.object(sw.proof, "sealed_payload"),
            patch.object(sw, "api", return_value={"id": 9}),
            patch.object(sw.pilot, "remove_owned_runner"),
            patch.object(sw, "inventory", return_value=[{"id": 1}]),
            self.assertRaises(ValueError),
        ):
            sw.recover_registration(state, [CORE], PACKAGE)
        state.update.assert_not_called()

    def test_failed_test_keeps_other_roots_and_exact_finalizer_available(self):
        graph = ["quality", "component", cohort.AGGREGATE]
        roster = {
            "quality": part("quality", "failure"),
            "component": part("component"),
            cohort.AGGREGATE: part(cohort.AGGREGATE),
        }
        self.assertEqual(
            cohort.candidates(graph, roster, finish_failed=True), [roster["component"]]
        )
        roster["component"] = part("component", "success")
        self.assertEqual(
            cohort.candidates(graph, roster, finish_failed=True),
            [roster[cohort.AGGREGATE]],
        )
        with self.assertRaises(ValueError):
            cohort.candidates(graph, roster)

    def test_failed_auth_cannot_release_mutation_two(self):
        graph = sorted(cohort.AUTH | cohort.PARTITIONS | {cohort.AGGREGATE})
        roster = {name: part(name, "success") for name in graph}
        roster["auth_3"] = part("auth_3", "failure")
        roster[cohort.AGGREGATE] = part(cohort.AGGREGATE)
        for conclusion in (None, "success"):
            roster["mutation_2"] = part("mutation_2", conclusion)
            with self.assertRaises(ValueError):
                cohort.candidates(graph, roster, finish_failed=True)
        roster["mutation_2"] = part("mutation_2", "skipped")
        self.assertEqual(
            cohort.candidates(graph, roster, finish_failed=True),
            [roster[cohort.AGGREGATE]],
        )
        with self.assertRaises(ValueError):
            cohort.candidates(graph, roster)

    def test_unassigned_failure_is_not_verified_terminal_evidence(self):
        graph = ["component", cohort.AGGREGATE]
        roster = {
            "component": part("component", "failure") | dict(runner_id=0),
            cohort.AGGREGATE: part(cohort.AGGREGATE),
        }
        with self.assertRaises(ValueError):
            cohort.candidates(graph, roster, finish_failed=True)
