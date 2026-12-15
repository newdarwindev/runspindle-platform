"""Bounded rolling admission, parallel execution and drain behavior."""

from contextlib import ExitStack, contextmanager
from types import SimpleNamespace as Obj
from unittest import TestCase
from unittest.mock import Mock, patch

from tools import strix_pilot as pilot
from tools.strix_ordinary import (
    pool_refill as refill,
    pool_schedule as schedule,
    pool_group as group,
    release as rel,
    pool_transition as transition,
)
from test_strix_pool import route, job, budget, ROOT, CORE, HEAD, IMAGE, PLATFORM

ROOT_ROUTE = route("runspindle", ROOT)
CORE_ROUTE = route("runspindle-core", CORE)
SLIM = pilot.MIXED_SLIM_LIMIT
FULL = pilot.STANDARD_GUEST_MEMORY_LIMIT


def sibling(name, number, run):
    return job(name, number) | dict(
        run_id=run, head_sha=f"{run:040x}", labels=[f"runspindle-strix-direct-{run}-1-{name}"]
    )


class PricingTests(TestCase):
    def test_bounded_distinct_runs_with_repeated_display_names(self):
        jobs = [sibling("quality", n, n + 1) for n in range(4)]
        plan = refill.contract(ROOT_ROUTE, ROOT, jobs)
        self.assertEqual(4, len(plan["layout"]))
        for extra in (
            sibling("quality", 9, 5),
            jobs[1],
            jobs[0] | dict(id=99),
            jobs[2] | dict(head_sha=HEAD),
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                refill.contract(ROOT_ROUTE, ROOT, [*jobs, extra])

    def test_reject_alias_assigned_wrong_attempt_and_changed_head(self):
        a, b = job("quality"), job("component", 1)
        for change in [
            dict(id=a["id"]),
            dict(labels=a["labels"]),
            dict(run_attempt=2),
            dict(head_sha="f" * 40),
            dict(status="in_progress"),
            dict(runner_name="other"),
            dict(runner_id=5),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                refill.contract(ROOT_ROUTE, ROOT, [a, b | change])
        with self.assertRaises(ValueError):
            refill.contract(ROOT_ROUTE, ROOT, [a, job("strix-linux-x64", 5)])
        with self.assertRaises(ValueError):
            refill.contract(ROOT_ROUTE, ROOT, [])

    def test_bound_exact_shard_and_release(self):
        j = job("quality")
        plan = refill.contract(ROOT_ROUTE, ROOT, [j])
        guard = Obj(
            ordinary=True,
            package=dict(pool=dict(refill={"release": IMAGE})),
            plan=plan,
            route=ROOT_ROUTE,
            workflow=ROOT,
            slot=3,
            job=j,
            limit=SLIM,
        )
        refill.member(guard)
        for change in [
            dict(limit=FULL),
            dict(slot=4),
            dict(slot=True),
            dict(workflow=CORE),
            dict(ordinary=False),
            dict(job=j | dict(id=900)),
            dict(package=dict(pool={})),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                refill.member(Obj(**(vars(guard) | change)))

    def test_peer_lease_must_be_from_same_exact_group(self):
        j = job("quality")
        plan = refill.contract(ROOT_ROUTE, ROOT, [j])
        scope = dict(
            id=j["id"],
            name=j["name"],
            run_id=j["run_id"],
            attempt=1,
            head_sha=j["head_sha"],
            label=j["labels"][0],
            slot=3,
            limit=SLIM,
        )
        self.assertTrue(refill.peer(plan, scope))
        for change in (
            dict(slot=4),
            dict(limit=FULL),
            dict(attempt=2),
            dict(id=9),
            dict(head_sha=IMAGE),
            dict(run_id=7),
            dict(name="other"),
            dict(label="*"),
        ):
            with self.subTest(change=change):
                self.assertFalse(refill.peer(plan, scope | change))

    def test_free_light_slot_can_fill_while_large_job_waits(self):
        heavy = job("auth_1")
        slim = job("quality", 3)
        busy = {0: FULL, 1: SLIM, 2: SLIM}
        self.assertEqual((3, slim, SLIM), refill.choose(CORE_ROUTE, CORE, [heavy, slim], busy, budget(), 0))
        self.assertIsNone(refill.choose(CORE_ROUTE, CORE, [heavy], busy, budget(), 0))
        self.assertIsNone(refill.choose(CORE_ROUTE, CORE, [slim], busy | {3: SLIM}, budget(), 0))
        self.assertEqual(
            (0, heavy, FULL), refill.choose(CORE_ROUTE, CORE, [heavy, slim], {1: SLIM, 2: SLIM}, budget(), 0)
        )

    def test_fully_charge_profiles_even_if_not_started(self):
        busy = {1: FULL, 2: FULL}
        only = [job("auth_2")]
        self.assertIsNone(refill.choose(CORE_ROUTE, CORE, only, busy, budget(), 0))
        selected = refill.choose(CORE_ROUTE, CORE, only, busy, budget(), 6 * pilot.GIB)
        self.assertEqual((0, only[0], FULL), selected)
        self.assertIsNone(refill.choose(CORE_ROUTE, CORE, only, busy | {3: SLIM}, budget(), 6 * pilot.GIB))
        platform = route("runspindle-platform", PLATFORM)
        self.assertIsNone(
            refill.choose(
                platform,
                PLATFORM,
                [job("quality")],
                {0: SLIM, 1: SLIM, 2: SLIM},
                budget(pool_free=219 * pilot.GIB),
                0,
            )
        )

    def test_intended_trial_digests_cannot_be_substituted(self):
        state = Mock()
        trials = [dict(level=n) for n in (2, 3, 4)]
        records = {schedule.key(IMAGE, n): t for n, t in enumerate(trials, 2)}
        state.get.side_effect = records.get
        binding = dict(release=IMAGE, trials=rel.sha(rel.canonical(trials)))
        package = {"pool": transition.policy(HEAD + HEAD[:24], binding)}
        for bad in [dict(release=IMAGE), binding | dict(trials=""), binding | dict(extra=True), {}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                transition.policy(IMAGE, bad)
        with patch.object(schedule, "bound_serial"), patch.object(schedule, "confirm") as confirm:
            self.assertEqual(4, schedule.ceiling(state, package))
            self.assertEqual([2, 3, 4], [c.args[2] for c in confirm.call_args_list])
            confirm.side_effect = ValueError
            with self.assertRaises(ValueError):
                schedule.ceiling(state, package)
            confirm.reset_mock(side_effect=True)
            trials[1]["level"] = 2
            with self.assertRaises(ValueError):
                schedule.ceiling(state, package)
            del records[schedule.key(IMAGE, 3)]
            with self.assertRaises(ValueError):
                schedule.ceiling(state, package)
            confirm.assert_not_called()


class CompletionTests(TestCase):
    def test_only_fully_verified_exits_are_reported(self):
        package = dict(pool={})
        plan = refill.contract(ROOT_ROUTE, ROOT, [job("quality")])
        digest = rel.sha(rel.canonical(package))

        def process(running, code):
            return Obj(is_alive=lambda: running, exitcode=code, join=Mock())

        live = process(True, None)
        done = process(False, 1)
        active = {0: (live, job("component", 9), SLIM), 1: (done, job("quality"), SLIM)}
        verify = Mock(return_value=dict(release=digest, limit=SLIM, job=100, conclusion="failure"))
        log = Mock()
        results = refill.take_finished(active, package, ROOT_ROUTE, ROOT, plan, log, verify)
        self.assertEqual("failure", results[0]["conclusion"])
        self.assertEqual({0}, set(active))
        self.assertEqual(1, verify.call_args.args[4])
        done.join.assert_called_once()
        live.join.assert_not_called()
        self.assertEqual("released", log.call_args.args[0])
        for result in (dict(release=digest, limit=FULL), dict(release=IMAGE, limit=SLIM)):
            verify.return_value = result
            active[1] = (done, job("quality"), SLIM)
            with self.assertRaises(ValueError):
                refill.take_finished(active, package, ROOT_ROUTE, ROOT, plan, log, verify)
            self.assertEqual("worker_held", log.call_args.args[0])

    def test_same_base_non_merging_only(self):
        initial = dict(number=1, head=HEAD, auto=None, base=IMAGE, workflow=ROOT)
        self.assertTrue(group.matches(initial, IMAGE, ROOT))
        for changed in [
            None,
            initial | dict(auto={"mergeMethod": "SQUASH"}),
            initial | dict(base=HEAD),
            initial | dict(workflow=CORE),
        ]:
            self.assertFalse(group.matches(changed, IMAGE, ROOT))
        row = dict(number=2, headRefOid="c" * 40, baseRefOid=IMAGE, autoMergeRequest=None, isDraft=False)
        coord = Obj(
            inbox=Obj(
                heads=[
                    (ROOT_ROUTE, row),
                    (ROOT_ROUTE, row | dict(number=1)),
                    (ROOT_ROUTE, row | dict(headRefOid=HEAD)),
                    (ROOT_ROUTE, row | dict(isDraft=True)),
                    (ROOT_ROUTE, row | dict(autoMergeRequest={"mergeMethod": "SQUASH"})),
                    (ROOT_ROUTE, row | dict(baseRefOid=HEAD)),
                    (CORE_ROUTE, row),
                ]
            ),
            recheck={},
        )
        self.assertEqual([row], group.eligible_rows(coord, ROOT_ROUTE, initial))
        coord.recheck[ROOT_ROUTE.repository, 2, "c" * 40, IMAGE] = float("inf")
        self.assertEqual([], group.eligible_rows(coord, ROOT_ROUTE, initial))

    def test_backfill_while_a_slow_peer_is_running(self):
        from tools.strix_ordinary import pool_dispatch as dispatch

        jobs = [sibling("component", i, i + 10) for i in range(4)] + [sibling("quality", 8, 10)]
        package = {"pool": {"refill": {"release": IMAGE}}}
        state = Mock()
        state.active.return_value = []
        coord = Obj(
            core_done=True, tether_done=True, package=package, stopping=Mock(), inbox=Obj(next=float("inf"))
        )
        coord.stopping.is_set.return_value = False
        timeline = []

        class Child:
            def __init__(self, target, args):
                self.job = args[2]
                self.slot = args[5]
                self.exitcode = 0
                self.ticks = 3 if self.job["id"] == 100 else 1

            def is_alive(self):
                return self.ticks > 0

            def start(self):
                timeline.append(("start", self.job["id"], self.slot))

            def join(self, timeout=None):
                self.ticks = max(0, self.ticks - 1) if timeout else 0

        def verified(pkg, r, j, w, code, plan, slot):
            timeline.append(("verified", j["id"], slot))
            return dict(job=j["id"], limit=SLIM, release=rel.sha(rel.canonical(pkg)))

        ctx = Obj(Process=Child, Barrier=Mock())
        with (
            patch.object(group, "gather", return_value=jobs),
            patch.object(group, "finish") as finish,
            patch.object(pilot, "get_context", return_value=ctx),
            patch.object(dispatch, "verify_done", side_effect=verified),
            patch.object(schedule, "ceiling", return_value=4),
            patch.object(schedule, "pressure"),
            patch.object(pilot, "observe_capacity", return_value=budget()),
            patch.object(pilot, "github_rate_limit_delay", return_value=0),
            patch.object(rel, "observe"),
            patch("tools.runner_fleet.github_jobs.inventory", return_value=[]),
        ):
            refill.dispatch(coord, state, ROOT_ROUTE, jobs[:1], ROOT, Mock())
        self.assertEqual(10, len(timeline))
        self.assertLess(timeline.index(("start", 108, 0)), timeline.index(("verified", 100, 3)))
        self.assertLess(timeline.index(("verified", 101, 0)), timeline.index(("start", 108, 0)))
        self.assertEqual(5, len({t[1] for t in timeline}))
        finish.assert_called_once()


class RecheckTests(TestCase):
    def test_pressure_wait_releases_manager_then_reacquires(self):
        from tools.strix_ordinary import pool_admission as admission

        occupancy = []

        @contextmanager
        def lock():
            self.assertFalse(occupancy)
            occupancy.append(True)
            try:
                yield
            finally:
                occupancy.clear()

        guard = Obj(state=Obj(lock=lock), route=ROOT_ROUTE, slot=1, job=job("quality"), locked=False)
        with (
            patch.object(schedule, "pressure", side_effect=[pilot.CapacityUnavailable(), None]) as pressure,
            patch.object(admission.time, "sleep", side_effect=lambda _: self.assertFalse(occupancy)),
            patch("tools.strix_ordinary.supervisor.log") as log,
            ExitStack() as stack,
        ):
            admission.PoolAdmission.acquire(guard, stack)
            self.assertTrue(guard.locked and occupancy)
            self.assertEqual(pressure.call_count, 2)
            self.assertEqual(log.call_args.args[0], "pressure_wait")
        self.assertFalse(guard.locked or occupancy)

    def test_persistent_pressure_is_bounded_and_never_authorizes(self):
        from tools.strix_ordinary import pool_admission as admission
        from contextlib import nullcontext

        guard = Obj(state=Obj(lock=nullcontext), route=ROOT_ROUTE, slot=1, job=job("quality"), locked=False)
        with (
            patch.object(schedule, "pressure", side_effect=pilot.CapacityUnavailable()),
            patch.object(admission.time, "monotonic", side_effect=[0, 10, 50]),
            patch.object(admission.time, "sleep") as wait,
            patch("tools.strix_ordinary.supervisor.log"),
            ExitStack() as stack,
            self.assertRaises(pilot.CapacityUnavailable),
        ):
            admission.PoolAdmission.acquire(guard, stack)
        wait.assert_called_once_with(2)
        self.assertFalse(guard.locked)

    def test_only_transient_unclaimed_exits_can_request_one_new_preflight(self):
        from tools.strix_ordinary import pool_dispatch as dispatch
        from tools.strix_ordinary import supervisor

        guard = Obj(reservation_id=None, package={})
        j = job("quality")
        for error, code in [
            (pilot.CapacityUnavailable("pressure"), 76),
            (pilot.GitHubUnavailable("unavailable"), 76),
            (ValueError("wrong pin"), 75),
            (pilot.GitHubRateLimited("rate"), 75),
        ]:
            with (
                patch.object(dispatch, "PoolAdmission", return_value=guard),
                patch.object(supervisor, "launch", side_effect=error),
                patch.object(supervisor, "log") as log,
                self.assertRaises(SystemExit) as result,
            ):
                dispatch.execute({}, ROOT_ROUTE, j, ROOT, {"refill": {}}, 0, Mock())
            self.assertEqual(code, result.exception.code)
            self.assertEqual(type(error).__name__, log.call_args.kwargs["reason"])
            self.assertNotIn(str(error), log.call_args.kwargs.values())
        guard.reservation_id = 45
        with (
            patch.object(dispatch, "PoolAdmission", return_value=guard),
            patch.object(supervisor, "launch", side_effect=pilot.CapacityUnavailable()),
            self.assertRaises(pilot.CapacityUnavailable),
        ):
            dispatch.execute({}, ROOT_ROUTE, j, ROOT, {"refill": {}}, 0, Mock())

    def test_retry_preserves_identity_and_cannot_turn_into_a_success(self):
        j = job("quality")
        proc = Mock(exitcode=76)
        proc.is_alive.return_value = False
        held, waiting, retried = [], [], set()
        verify = Mock(side_effect=ValueError("claim exists"))

        def finish():
            return refill.take_finished(
                {1: (proc, j, SLIM)},
                {},
                ROOT_ROUTE,
                ROOT,
                {},
                Mock(),
                verify,
                state=Mock(),
                held=held,
                waiting=waiting,
                retried=retried,
            )

        with patch.object(refill, "unclaimed", side_effect=[True, True, False]):
            self.assertEqual(finish(), [])
            self.assertEqual(waiting, [j])
            self.assertEqual(held, [])
            self.assertEqual(retried, {j["id"]})
            waiting.pop()
            self.assertEqual(finish(), [])
            self.assertEqual(held, [j])
            self.assertFalse(waiting)
            verify.assert_not_called()
            with self.assertRaises(ValueError):
                finish()
        self.assertFalse(waiting)

    def test_unknown_attempt_or_already_claimed_work_is_never_deferred_as_empty(self):
        state = Mock()
        state.active.return_value = []
        state.get.return_value = None
        state.db.execute.return_value.fetchone.return_value = None
        j = job("quality")
        self.assertTrue(refill.unclaimed(state, ROOT_ROUTE, j, 2))
        state.get.side_effect = [None, {"reservation": 33}]
        self.assertFalse(refill.unclaimed(state, ROOT_ROUTE, j, 2))
        state.get.side_effect = None
        state.active.return_value = [dict(slot=2)]
        self.assertFalse(refill.unclaimed(state, ROOT_ROUTE, j, 2))
        state.active.return_value = []
        state.db.execute.return_value.fetchone.return_value = (1,)
        self.assertFalse(refill.unclaimed(state, ROOT_ROUTE, j, 2))

    def test_deferral_never_counts_as_success(self):
        j = job("quality")
        process = Mock(exitcode=75)
        process.is_alive.return_value = False
        held = []
        log, verify = Mock(), Mock()
        verify.side_effect = ValueError("unknown guest")
        with patch.object(refill, "unclaimed", return_value=True):
            done = refill.take_finished(
                {0: (process, j, SLIM)}, {}, ROOT_ROUTE, ROOT, {}, log, verify, state=Mock(), held=held
            )
        self.assertEqual("deferred", log.call_args.args[0])
        self.assertEqual([], done)
        self.assertEqual([j], held)
        verify.assert_not_called()
        with patch.object(refill, "unclaimed", return_value=False), self.assertRaises(ValueError):
            refill.take_finished(
                {0: (process, j, SLIM)}, {}, ROOT_ROUTE, ROOT, {}, log, verify, state=Mock(), held=held
            )
        self.assertEqual("worker_held", log.call_args.args[0])

    def test_no_malformed_identity_or_dependent_shard(self):
        for change in [
            dict(id=True),
            dict(run_attempt="1"),
            dict(head_sha="abc"),
            dict(conclusion="success"),
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                refill.contract(ROOT_ROUTE, ROOT, [job("quality") | change])
        with self.assertRaises(ValueError):
            refill.contract(ROOT_ROUTE, CORE, [job("quality")])
        with self.assertRaises(ValueError):
            refill.contract(CORE_ROUTE, CORE, [job("auth_1"), job("mutation_2", 1)])

    def test_gather_requires_matching_current_revision_and_primary(self):
        jobs = [job("quality")]
        peer = sibling("component", 1, 10)
        primary = dict(number=17, head=HEAD, base="a" * 40, auto=None, workflow=ROOT)
        secondary = primary | dict(number=18, head=peer["head_sha"])
        coord = Mock()
        coord.stopping.is_set.return_value = False
        current = Obj(run_id=10, attempt=1, sha=peer["head_sha"], workflow_blob=ROOT)
        observed = {HEAD: primary, peer["head_sha"]: secondary}
        with (
            patch.object(group, "runs", return_value=[10]),
            patch.object(group.pr, "intent_for", side_effect=lambda _, sha: observed.get(sha)),
            patch.object(group.cohort, "reconcile", return_value=(current, [peer], [])),
        ):
            self.assertEqual(jobs + [peer], group.gather(coord, Mock(), ROOT_ROUTE, jobs, ROOT, Mock()))
            for drift in [
                dict(base=HEAD),
                dict(workflow=CORE),
                dict(number=17),
                dict(auto={"enabledBy": True}),
            ]:
                observed[peer["head_sha"]] = secondary | drift
                with self.subTest(drift=drift):
                    self.assertEqual(jobs, group.gather(coord, Mock(), ROOT_ROUTE, jobs, ROOT, Mock()))
        self.assertEqual(4, coord.refuse.call_count)

    def test_primary_auto_merge_cannot_queue_a_peer(self):
        coord = Mock()
        with patch.object(
            group.pr, "intent_for", return_value=dict(base=HEAD, auto={"mergeMethod": "SQUASH"})
        ):
            self.assertEqual([], group.runs(coord, Mock(), ROOT_ROUTE, [job("component")], ROOT, Mock()))
        coord.submit.assert_not_called()

    def test_changed_revision_or_existing_live_job_not_resubmitted(self):
        jobs = [job("quality"), job("component", 2)]
        primary = dict(number=11, head=HEAD, base=IMAGE, auto=None, workflow=ROOT, branch="ci/first")
        peer = dict(number=12, head="d" * 40, base=IMAGE, auto=None, workflow=ROOT, branch="ci/peer")
        own = dict(
            id=5, head_branch="ci/first", run_attempt=1, head_sha=HEAD, event="push", status="in_progress"
        )
        another = own | dict(id=8, head_branch="ci/peer", head_sha=peer["head"])
        coord = Obj(
            routes=[ROOT_ROUTE],
            held={},
            recheck={},
            stopping=Mock(),
            submit=Mock(),
            inbox=Obj(queue=[Obj(index=0, run=8, head=peer["head"], attempt=1)], heads=[]),
            package={
                "repos": {
                    ROOT_ROUTE.repository: {
                        "workflows": {ROOT: {"jobs": ["quality", "component", "strix-linux-x64"]}}
                    }
                }
            },
        )
        coord.stopping.is_set.return_value = False
        with (
            patch.object(group.pr, "intent_for", side_effect=lambda _, sha: primary if sha == HEAD else peer),
            patch.object(pilot, "api", side_effect=[own, another, own]),
            patch.object(pilot, "github_rate_limit_delay", return_value=0),
            patch.object(group.pr, "workflow", return_value=CORE),
        ):
            self.assertEqual([8], group.runs(coord, Mock(), ROOT_ROUTE, jobs, ROOT, Mock()))
            coord.inbox.queue = []
            coord.inbox.heads = [
                (
                    ROOT_ROUTE,
                    dict(
                        number=14,
                        headRefOid=peer["head"],
                        baseRefOid=IMAGE,
                        isDraft=False,
                        autoMergeRequest=None,
                    ),
                )
            ]
            self.assertEqual([], group.runs(coord, Mock(), ROOT_ROUTE, jobs, ROOT, Mock()))
        coord.submit.assert_not_called()

    def test_slow_peer_listing_only_rechecks_the_existing_publication(self):
        primary = dict(number=1, head=HEAD, auto=None, base=IMAGE, workflow=ROOT, branch="ci/test")
        peer = primary | dict(number=2, head="d" * 40, branch="ci/peer")
        own = dict(id=5, head_branch="ci/test", head_sha=HEAD, run_attempt=1, event="push", status="queued")
        other = own | dict(id=6, head_branch=peer["branch"], head_sha=peer["head"])
        coord = Mock(
            routes=[ROOT_ROUTE],
            held={},
            recheck={},
            inbox=Obj(queue=[]),
            package={
                "repos": {
                    ROOT_ROUTE.repository: {
                        "workflows": {ROOT: {"jobs": ["quality", "component", "strix-linux-x64"]}}
                    }
                }
            },
        )
        coord.stopping.is_set.return_value = False
        coord.stopping.wait.return_value = False
        coord.submit.return_value = None
        coord.published.side_effect = [None, other]
        state = Mock()
        with (
            patch.object(group.pr, "intent_for", side_effect=lambda _, sha: primary if sha == HEAD else peer),
            patch.object(group, "eligible_rows", return_value=[dict(number=2, headRefOid=peer["head"])]),
            patch.object(pilot, "api", return_value=own),
            patch.object(pilot, "github_rate_limit_delay", return_value=0),
            patch.object(group.pr, "workflow", return_value=ROOT),
        ):
            found = group.runs(coord, state, ROOT_ROUTE, [job("quality"), job("component", 2)], ROOT, Mock())
        self.assertEqual([6], found)
        coord.submit.assert_called_once_with(state, ROOT_ROUTE, 2, peer["head"])
        self.assertEqual([5, 6], [c.args[0] for c in coord.stopping.wait.call_args_list])
        self.assertEqual(
            [(ROOT_ROUTE, 2, peer["head"])] * 2, [c.args for c in coord.published.call_args_list]
        )
