"""Fail-closed serial service tests. No external calls or production state."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import copy
import sqlite3
import time

from tools import strix_pilot as pilot
from tools.runner_fleet import github_jobs as jobs
from tools.runner_fleet.state import State
from tools.strix_ordinary import release, admission, cohort, proof, submission as pr, witness

HEAD = "a" * 40
BASE = "b" * 40
BLOB = "c" * 40
ROUTE = jobs.Route(cohort.CORE, 1456479093, 417698608, BLOB)
GRAPH = [
    "quality",
    "component",
    "rust",
    "mutation_1",
    *sorted(cohort.AUTH),
    "mutation_2",
    "mutation_3",
    "mutation_4",
    cohort.AGGREGATE,
]


def connection(*nodes):
    return dict(totalCount=len(nodes), nodes=list(nodes))


def pull(*contexts, head=HEAD):
    commit = dict(oid=head, statusCheckRollup=dict(contexts=connection(*contexts)))
    return dict(
        number=91,
        state="OPEN",
        isDraft=False,
        isCrossRepository=False,
        author=dict(login="newdarwindev"),
        headRepository=dict(nameWithOwner=ROUTE.repository, databaseId=ROUTE.repository_id),
        headRefOid=head,
        headRef=dict(target=dict(oid=head)),
        headRefName="fix/work",
        baseRefName="main",
        baseRefOid=BASE,
        mergeable="MERGEABLE",
        mergeStateStatus="BLOCKED",
        reviewDecision=None,
        isInMergeQueue=False,
        autoMergeRequest=None,
        reviewThreads=connection(),
        commits=connection(dict(commit=commit)),
    )


def job(name):
    return dict(
        name="validation / " + name,
        id=100 + GRAPH.index(name),
        head_sha=HEAD,
        run_id=12,
        run_attempt=2,
        labels=["runspindle-strix-direct-12-2-" + name],
        status="queued",
        conclusion=None,
        runner_id=None,
        runner_name=None,
    )


class SubmissionTests(TestCase):
    def test_draft_ready_and_new_commit(self):
        row = pull()
        self.assertFalse(pr.eligible(ROUTE, row | dict(isDraft=True), BASE))
        self.assertTrue(pr.eligible(ROUTE, row, BASE))
        self.assertTrue(pr.eligible(ROUTE, pull(head="f" * 40), BASE))
        self.assertNotEqual(pr.branch_for(91, HEAD), pr.branch_for(91, "f" * 40))
        self.assertTrue(ROUTE.accepts_source("push", pr.branch_for(91, HEAD)))
        self.assertFalse(ROUTE.accepts_source("push", "ci/x/y"))
        self.assertFalse(ROUTE.accepts_source("pull_request", "ci/x"))

    def test_refuse_ineligible_and_unauthorized(self):
        for field, value in dict(
            isDraft=True,
            state="CLOSED",
            author={"login": "other"},
            headRef=None,
            headRefName="ci/original",
            headRepository={},
            baseRefOid=HEAD,
            isCrossRepository=True,
            mergeable="CONFLICTING",
            mergeStateStatus="BEHIND",
            baseRefName="private",
            isInMergeQueue=True,
            reviewDecision="CHANGES_REQUESTED",
            reviewThreads=connection(dict(isResolved=False)),
            autoMergeRequest=dict(enabledBy=dict(login="other"), mergeMethod="SQUASH"),
        ).items():
            with self.subTest(field=field):
                self.assertFalse(pr.eligible(ROUTE, pull() | {field: value}, BASE))
        with self.assertRaises(ValueError):
            pr.eligible(ROUTE, pull() | dict(reviewThreads=dict(totalCount=1, nodes=[])), BASE)

    def test_required_check_not_kpi_and_one_failed_exact_exception(self):
        self.assertTrue(pr.eligible(ROUTE, pull(dict(name="KPI", conclusion="SUCCESS")), BASE))
        check = dict(
            name=pr.CONTEXT,
            conclusion="FAILURE",
            databaseId=71,
            __typename="CheckRun",
            checkSuite=dict(app=dict(databaseId=pr.APP), workflowRun=dict(databaseId=31)),
        )
        retry = dict(job=71, run=31, number=91, head=HEAD)
        self.assertFalse(pr.eligible(ROUTE, pull(check), BASE))
        self.assertTrue(pr.eligible(ROUTE, pull(check), BASE, exceptional=retry))
        for change in (dict(databaseId=72), dict(conclusion="SUCCESS"), dict(conclusion=None)):
            self.assertFalse(pr.eligible(ROUTE, pull(check | change), BASE, exceptional=retry))
        self.assertFalse(pr.eligible(ROUTE, pull(dict(context=pr.CONTEXT, state="SUCCESS")), BASE))
        self.assertFalse(pr.eligible(ROUTE, pull(check), BASE, running=32))
        self.assertTrue(pr.eligible(ROUTE, pull(check), BASE, running=31))

    def test_one_create_and_ambiguous_outcome_is_not_retried(self):
        with TemporaryDirectory() as root:
            state = State(root)
            self.addCleanup(state.db.close)
            with (
                patch.object(pr, "current", return_value=(BASE, pull())),
                patch.object(pr, "workflow", return_value=BLOB),
                patch.object(pr, "existing", return_value=[]),
                patch.object(pr, "create_ref", side_effect=ValueError("uncertain")) as send,
            ):
                args = (state, lambda *_: [], ROUTE, 91, HEAD, {"workflows": {}}, lambda: None)
                with self.assertRaisesRegex(ValueError, "uncertain"):
                    pr.publish(*args)
                with self.assertRaises(sqlite3.IntegrityError):
                    pr.publish(*args)
                send.assert_called_once_with(ROUTE, pr.branch_for(91, HEAD), HEAD)

    def test_recheck_prevents_publication_after_source_change(self):
        with TemporaryDirectory() as root:
            state = State(root)
            self.addCleanup(state.db.close)
            with (
                patch.object(pr, "current", side_effect=[(BASE, pull()), (HEAD, pull())]),
                patch.object(pr, "workflow", return_value=BLOB),
                patch.object(pr, "existing", return_value=[]),
                patch.object(pr, "create_ref") as send,
            ):
                with self.assertRaisesRegex(ValueError, "stale"):
                    pr.publish(state, lambda *_: [], ROUTE, 91, HEAD, {"workflows": {}}, lambda: None)
                send.assert_not_called()
                self.assertEqual(0, state.db.execute("SELECT count(*) FROM control").fetchone()[0])

    def test_branch_protection_and_exclusive_writer(self):
        def api(_, path):
            if path.endswith("/main"):
                return dict(name="main", protected=True, commit=dict(sha=BASE))
            if path.endswith("/protection"):
                return dict(
                    required_status_checks=dict(strict=True, checks=[dict(context=pr.CONTEXT, app_id=pr.APP)])
                )
            if "/collaborators" in path:
                return writers
            return dict(id=pr.OWNER)

        writers = [dict(id=pr.OWNER, permissions=dict(push=True))]
        pr.trusted(api, ROUTE, BASE)
        writers.append(dict(id=717, permissions=dict(push=True)))
        with self.assertRaises(ValueError):
            pr.trusted(api, ROUTE, BASE)

    def test_workflow_and_partition_pin_drift(self):
        def api(_, path):
            item = "validation-partitions.json" if "partitions" in path else ROUTE.workflow_path
            return dict(type="file", path=item, sha=HEAD if "partitions" in path else BLOB)

        for allowed in ({}, {BLOB: dict(partitions=[BASE])}):
            with self.assertRaises(ValueError):
                pr.workflow(api, ROUTE, HEAD, allowed)
        self.assertEqual(BLOB, pr.workflow(api, ROUTE, HEAD, {BLOB: dict(partitions=[HEAD])}))


class SerialTests(TestCase):
    def test_simple_service_must_finish_exec_for_same_invocation(self):
        owner = ["a" * 32, 1, 2, 3]
        row = dict(
            ActiveState="active",
            SubState="running",
            LoadState="loaded",
            ControlPID="0",
            MainPID="50",
            InvocationID="c" * 32,
            NRestarts="0",
            ControlGroup="/system.slice/" + witness.UNIT,
        )
        with (
            patch.object(witness, "unit_info", return_value=row),
            patch.object(witness, "marker", return_value=owner),
            patch.object(Path, "read_text", side_effect=["50", "(sd-executor)", "50", "qemu-system-x86"]),
            patch.object(witness.os, "readlink", return_value="/usr/bin/qemu-system-x86_64"),
            patch.object(witness.time, "sleep"),
        ):
            self.assertEqual(row, witness.running(owner, attempts=2))
        for change in (dict(MainPID="51"), dict(InvocationID="b" * 32), dict(NRestarts="1")):
            with (
                patch.object(witness, "unit_info", side_effect=[row, row | change]),
                patch.object(witness, "marker", return_value=owner),
                patch.object(Path, "read_text", side_effect=["50", "(sd-executor)"]),
                patch.object(witness.time, "sleep"),
                self.assertRaises(ValueError),
            ):
                witness.running(owner, attempts=2)

    def test_failed_or_uncertain_claim_is_not_a_retry_grant(self):
        for phase in ("destroyed", "uncertain", "starting"):
            prior = dict(id="r", phase=phase, slot=0)
            with self.assertRaises(ValueError):
                admission.remaining_keys(
                    None, dict(id=9, run_id=1, attempt=2), "quality", "repo", [prior], {}
                )

    def test_full_auth_roster_and_phase_order(self):
        pending = {name: job(name) for name in GRAPH}
        order = []
        while ready := cohort.candidates(GRAPH, pending):
            row = ready[0]
            order.append(row["name"].removeprefix("validation / "))
            row.update(status="completed", conclusion="success")
        self.assertEqual(GRAPH, order)
        pending["auth_1"]["conclusion"] = "failure"
        with self.assertRaises(ValueError):
            cohort.candidates(GRAPH, pending)

    def test_missing_roots_early_aggregate_and_assigned_queue(self):
        roster = {n: job(n) for n in GRAPH}
        for field, new in (
            ("auth_4", None),
            ("mutation_2", dict(status="completed", conclusion="success")),
            (cohort.AGGREGATE, dict(status="completed", conclusion="success")),
            ("rust", dict(runner_id=23)),
        ):
            altered = copy.deepcopy(roster)
            if new is None:
                del altered[field]
            else:
                altered[field].update(new)
            with self.assertRaises(ValueError):
                cohort.candidates(GRAPH, altered)

    def test_no_repeated_job_or_generic_label(self):
        roster = [job(n) for n in GRAPH]
        self.assertEqual(len(cohort.names(roster, 12, 2, HEAD, GRAPH)), 13)
        for key, value in dict(
            id=101,
            labels=["self-hosted"],
            name="validation / auth_6",
            head_sha=BASE,
            run_id=13,
            run_attempt=1,
        ).items():
            with self.assertRaises(ValueError):
                cohort.names([roster[0] | {key: value}, *roster[1:]], 12, 2, HEAD, GRAPH)

    def test_transaction_rolls_back_on_guard_failure_and_duplicate(self):
        selected = job("quality")
        guard = SimpleNamespace(
            worker_proof=object(),
            job=selected,
            route=ROUTE,
            repo="runspindle-core",
            identity=dict(id=selected["id"], run_id=12),
            image=Path("/fixture"),
            digest="f" * 64,
            scope=lambda: {"generation": "g"},
            reservation=Mock(),
            verify_selected=Mock(),
            keys=("job", "run_name"),
            checked=time.monotonic(),
        )
        details = dict(
            direct_batch=None,
            workflow_id=ROUTE.workflow_id,
            image_path=str(guard.image),
            image_sha256=guard.digest,
            run_id=12,
        )
        with TemporaryDirectory() as root:
            state = admission.state_for(State, guard)(root)
            with closing(state.db):
                guard.verify_selected.side_effect = ValueError("changed")
                with self.assertRaisesRegex(ValueError, "changed"):
                    state.reserve(selected | dict(repository=guard.repo), details=details)
                self.assertEqual(state.active(), [])
                self.assertIsNone(state.get("job"))
                guard.verify_selected.side_effect = None
                row = state.reserve(selected | dict(repository=guard.repo), details=details)
                self.assertEqual(row["slot"], 0)
                self.assertEqual(state.get("job"), state.get("run_name"))
                state.update(row, "destroyed")
                with self.assertRaises(sqlite3.IntegrityError):
                    state.reserve(selected | dict(repository=guard.repo), details=details)
                self.assertEqual(state.active(), [])
                self.assertEqual(state.db.execute("SELECT count(*) FROM resources").fetchone()[0], 1)

    def test_eight_guest_pins(self):
        pins = pilot.ROOT_VALIDATION_IMAGE_PINS
        resource = dict(id="g", slot=0)
        obs = dict(
            instance=dict(
                resource="g",
                slot=0,
                image_sha256=pins["sha256"],
                image_source_sha=pins["source_sha"],
                **{k: pins[k] for k in ("controller_sha256", "recipe_sha256", "tool_closure_sha256")},
            ),
            **{
                k: pins[k]
                for k in ("rust_closure_sha256", "builder_archive_sha256", "quality_closure_sha256")
            },
        )
        self.assertEqual(obs, admission.check_guest(obs, resource, pins))
        for k in pins:
            with self.assertRaises(ValueError):
                admission.check_guest(obs, resource, pins | {k: "different"})

    def test_platform_checkout_migration_requires_one_exact_selected_blob(self):
        old = jobs.Route(jobs.PLATFORM, 1456482803, jobs.PLATFORM_CI_WORKFLOW, jobs.PLATFORM_CI_BLOB)
        new = replace(old, workflow_blob=jobs.PLATFORM_CI_NODE24_BLOB)
        self.assertNotEqual(old, new)
        self.assertEqual(pilot.pinned_job_image(old), pilot.pinned_job_image(new))
        repo = dict(id=new.repository_id, full_name=new.repository, private=new.private)
        row = dict(
            id=81,
            workflow_id=new.workflow_id,
            path=new.workflow_path,
            head_sha=HEAD,
            head_branch="main",
            event="workflow_run",
            run_attempt=1,
            status="queued",
            actor={"id": 12},
            triggering_actor={"id": 12},
            repository=repo,
            head_repository=repo,
        )

        def observe(route, blob):
            read = Mock(side_effect=[row, {"type": "file", "sha": blob}])
            return jobs.observe_push(read, route, 81, statuses=("queued",), actor_ids={12})

        for selected, other in ((old, new), (new, old)):
            observed = observe(selected, selected.workflow_blob)
            self.assertEqual(observed.workflow_blob, selected.workflow_blob)
            with self.assertRaises(jobs.RoutingError):
                observe(selected, other.workflow_blob)
            with self.assertRaises(jobs.RoutingError):
                replace(selected, additional_workflow_blobs=(other.workflow_blob,))
            with self.assertRaises(jobs.RoutingError):
                replace(selected, repository_id=13)
        with self.assertRaises(jobs.RoutingError):
            replace(new, workflow_blob="fb2d8f86344b9900d38f798003a11f3df57816ba")

    def test_exact_eleven_auxiliary_workflows(self):
        routes = [
            jobs.Route(repo, rid, wid, record[2])
            for repo, rid, definitions in [
                (jobs.CONSOLE, 1456481885, jobs.CONSOLE_LANES),
                (jobs.HOST, 1456479612, jobs.HOST_LANES),
                (jobs.TETHER, 1456480763, jobs.TETHER_LANES),
            ]
            for wid, record in definitions.items()
        ]
        routes.extend(jobs.Route(repo, r[0], wid, r[3]) for (repo, wid), r in jobs.EXTRA_DIRECT_LANES.items())
        routes.append(jobs.Route(jobs.PLATFORM, 1456482803, jobs.PLATFORM_CI_WORKFLOW, jobs.PLATFORM_CI_BLOB))
        self.assertEqual(11, len(routes))
        for route in routes:
            self.assertTrue(pilot.reviewed_auxiliary(route))
            self.assertEqual(pilot.pinned_job_image(route), (pilot.IMAGE, pilot.IMAGE_SHA, pilot.MANIFEST))
            with self.assertRaises(ValueError):
                replace(route, workflow_blob=HEAD)
            with self.assertRaises(ValueError):
                pilot.pinned_job_image(route, pilot.ROOT_VALIDATION_IMAGE_PINS)
            with self.assertRaises(ValueError):
                pilot.require_root_ordinary_profile(
                    route,
                    lane="direct",
                    smoke=None,
                    batch="batch",
                    expanded=False,
                    prepared=False,
                    compact=False,
                )
        with self.assertRaises(ValueError):
            pilot.pinned_job_image(replace(ROUTE, workflow_id=1))

    def test_cannot_attribute_another_generation_or_an_incomplete_stop(self):
        start = dict(
            phase="start",
            owner=["abc", 1, 2, 3],
            slot=0,
            boot="b",
            generation="g",
            resource="abc",
            job=27,
            attempt=1,
            run=20,
            reservation=4,
            monotonic_us=100,
        )
        stop = start | dict(phase="stop", monotonic_us=130)
        events = [("start", "done", 95), ("stop", "done", 120)]
        witness.check_stop(start, stop, events)
        for key in (
            "owner",
            "generation",
            "resource",
            "reservation",
            "attempt",
            "slot",
            "boot",
            "run",
            "job",
        ):
            with self.assertRaises(ValueError):
                witness.check_stop(start, stop | {key: None}, events)
        for invalid in (
            events[:1],
            events * 2,
            [events[0], ("stop", "failed", 120)],
            [events[0], ("stop", "done", 200)],
        ):
            with self.assertRaises(ValueError):
                witness.check_stop(start, stop, invalid)

    def test_no_parallel_or_reused_claims(self):
        fields = "job name runner_id resource generation invocation reservation".split()
        first = dict.fromkeys(fields, 1) | dict(started=1, released=2)
        second = dict.fromkeys(fields, 2) | dict(started=3, released=4)
        self.assertEqual([first, second], proof.serial_order([second, first]))
        for field in fields + ["started"]:
            with self.assertRaises(ValueError):
                proof.serial_order([first, second | {field: 1}])

    def test_wrong_signature_epoch_or_scope_denied(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.exceptions import InvalidSignature

        key = Ed25519PrivateKey.generate()
        obj = dict(
            epoch=7,
            host="kali-strix1",
            owner=release.OWNER,
            image=release.IMAGE,
            slots=[0],
            legacy_dispatcher=release.PREVIOUS,
            release="fixture",
        )
        raw = release.canonical(obj)
        selector = dict(
            epoch=7,
            release="fixture",
            public=key.public_key().public_bytes_raw().hex(),
            digest=release.sha(raw),
        )
        signature = key.sign(release.PREFIX + raw)
        self.assertEqual(obj, release.verify_signature(selector, raw, signature))
        with self.assertRaises(InvalidSignature):
            release.verify_signature(selector, raw, b"x" * 64)
        with self.assertRaises(ValueError):
            release.verify_signature(selector | dict(epoch=8), raw, signature)
        altered = release.canonical(obj | dict(slots=[0, 1]))
        with self.assertRaises(ValueError):
            release.verify_signature(
                selector | dict(digest=release.sha(altered)), altered, key.sign(release.PREFIX + altered)
            )
