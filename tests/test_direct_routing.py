import fcntl
import hashlib
import json
import time
import unittest
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from tools import strix_pilot
from tools.runner_fleet import direct_routing, github_jobs
from tools.runner_fleet.github_jobs import (
    CONSOLE,
    CONSOLE_LANES,
    HOST_LANES,
    LAB,
    NEXT,
    PLATFORM,
    PLATFORM_CI_BLOB,
    PLATFORM_CI_WORKFLOW,
    Attempt,
    Route,
    RoutingError,
)


class PinnedJobImageTest(unittest.TestCase):
    def test_root_validation_uses_its_sealed_policy_image_only_for_workflow_417698597(
        self,
    ):
        root = Route(
            "newdarwindev/runspindle",
            1456485871,
            417698597,
            "a" * 40,
        )
        self.assertEqual(
            strix_pilot.pinned_job_image(root, strix_pilot.ROOT_VALIDATION_IMAGE_PINS),
            strix_pilot.shared_validation_image(strix_pilot.ROOT_VALIDATION_IMAGE_PINS),
        )
        other_root_workflow = Route(
            "newdarwindev/runspindle",
            1456485871,
            417698596,
            "a" * 40,
        )
        with self.assertRaisesRegex(
            RoutingError, "unsupported ordinary validation workflow"
        ):
            strix_pilot.pinned_job_image(other_root_workflow)

    def test_statusline_uses_its_verified_candidate_only_for_its_pinned_workflow(self):
        route = Route(
            github_jobs.STATUSLINE,
            github_jobs.STATUSLINE_REPOSITORY_ID,
            github_jobs.STATUSLINE_WORKFLOW_ID,
            github_jobs.STATUSLINE_WORKFLOW_BLOB,
        )
        self.assertEqual(
            strix_pilot.pinned_job_image(route),
            (
                strix_pilot.STATUSLINE_IMAGE,
                strix_pilot.STATUSLINE_IMAGE_SHA,
                strix_pilot.STATUSLINE_MANIFEST,
            ),
        )

        browser = Route(
            "newdarwindev/runspindle-browser",
            1456480210,
            strix_pilot.VALIDATION_WORKFLOWS["newdarwindev/runspindle-browser"],
            "a" * 40,
        )
        self.assertEqual(
            strix_pilot.pinned_job_image(
                browser, strix_pilot.ROOT_VALIDATION_IMAGE_PINS
            ),
            strix_pilot.shared_validation_image(strix_pilot.ROOT_VALIDATION_IMAGE_PINS),
        )

        platform = Route(
            strix_pilot.PLATFORM_REPOSITORY,
            1456482803,
            strix_pilot.PLATFORM_VALIDATION_WORKFLOW,
            "a" * 40,
        )
        self.assertEqual(
            strix_pilot.pinned_job_image(
                platform, strix_pilot.ROOT_VALIDATION_IMAGE_PINS
            ),
            strix_pilot.shared_validation_image(strix_pilot.ROOT_VALIDATION_IMAGE_PINS),
        )

    def test_uncertain_cleanup_keeps_only_historical_pins_for_each_route(self):
        allowed = strix_pilot.stopped_image_shas
        platform = strix_pilot.PLATFORM_REPOSITORY
        statusline = strix_pilot.STATUSLINE_REPOSITORY
        self.assertIn(
            strix_pilot.PLATFORM_VALIDATION_IMAGE_SHA,
            allowed(platform, strix_pilot.PLATFORM_VALIDATION_WORKFLOW),
        )
        self.assertIn(
            strix_pilot.VALIDATION_IMAGE_SHA,
            allowed(platform, strix_pilot.PLATFORM_VALIDATION_WORKFLOW),
        )
        self.assertNotIn(
            strix_pilot.STATUSLINE_IMAGE_SHA,
            allowed(platform, strix_pilot.PLATFORM_VALIDATION_WORKFLOW),
        )
        self.assertEqual(
            allowed(statusline, strix_pilot.VALIDATION_WORKFLOWS[statusline]),
            (strix_pilot.IMAGE_SHA, strix_pilot.STATUSLINE_IMAGE_SHA),
        )
        self.assertEqual(allowed(platform, 1), (strix_pilot.IMAGE_SHA,))

    def test_uncertain_cleanup_accepts_new_pins_without_cross_route_substitution(self):
        state = Mock()
        label = "runspindle-strix-direct-123-1-quality"
        event = json.dumps({"job": {"labels": [label], "id": 456, "run_id": 123}})
        state.db.execute.return_value.fetchall.return_value = [(event,)]
        guest = {"resource_id": "abc", "ActiveState": "inactive", "MainPID": 0}

        def resource(repository, workflow_id, image_sha):
            return {
                "id": "abc",
                "slot": 0,
                "repository": repository,
                "phase": "cleaning",
                "runner_name": "runspindle-fleet-abc",
                "requested_job": 456,
                "details": {
                    "isolated_direct_pilot": True,
                    "workflow_id": workflow_id,
                    "image_sha256": image_sha,
                    "guest_payload_disposal": {},
                    "run_id": 123,
                },
            }

        platform_id = strix_pilot.PLATFORM_VALIDATION_WORKFLOW
        statusline_id = strix_pilot.VALIDATION_WORKFLOWS[
            strix_pilot.STATUSLINE_REPOSITORY
        ]
        with patch.object(Path, "exists", return_value=False):
            for repository, workflow_id, image_sha in (
                ("runspindle-platform", platform_id, strix_pilot.VALIDATION_IMAGE_SHA),
                (
                    "runspindle-platform",
                    platform_id,
                    strix_pilot.PLATFORM_VALIDATION_IMAGE_SHA,
                ),
                (
                    "custom-estimated-thread-cost",
                    statusline_id,
                    strix_pilot.STATUSLINE_IMAGE_SHA,
                ),
            ):
                with self.subTest(repository=repository, image_sha=image_sha):
                    row = resource(repository, workflow_id, image_sha)
                    self.assertEqual(
                        strix_pilot.verified_stopped_resource(
                            state,
                            Mock(),
                            Mock(return_value=guest),
                            row,
                        )[0],
                        f"newdarwindev/{repository}",
                    )
            for repository, workflow_id, image_sha in (
                ("runspindle-platform", platform_id, strix_pilot.STATUSLINE_IMAGE_SHA),
                (
                    "custom-estimated-thread-cost",
                    statusline_id,
                    strix_pilot.PLATFORM_VALIDATION_IMAGE_SHA,
                ),
                ("runspindle-platform", 1, strix_pilot.PLATFORM_VALIDATION_IMAGE_SHA),
            ):
                with self.subTest(repository=repository, workflow_id=workflow_id):
                    with self.assertRaisesRegex(RuntimeError, "occupied or unresolved"):
                        strix_pilot.verified_stopped_resource(
                            state,
                            Mock(),
                            Mock(return_value=guest),
                            resource(repository, workflow_id, image_sha),
                        )

    def test_exact_platform_disk_plan_and_peer_reservation(self):
        platform = Route(
            strix_pilot.PLATFORM_REPOSITORY,
            1456482803,
            strix_pilot.PLATFORM_VALIDATION_WORKFLOW,
            "a" * 40,
        )
        statusline = Route(
            github_jobs.STATUSLINE,
            github_jobs.STATUSLINE_REPOSITORY_ID,
            github_jobs.STATUSLINE_WORKFLOW_ID,
            github_jobs.STATUSLINE_WORKFLOW_BLOB,
        )
        self.assertEqual(
            strix_pilot.guest_disk_plan(platform), (48, 24 * strix_pilot.GIB)
        )
        self.assertEqual(strix_pilot.guest_disk_plan(statusline), (24, 0))
        self.assertEqual(strix_pilot.guest_disk_plan(None), (24, 0))
        self.assertEqual(
            strix_pilot.occupied_disk_extra(
                [
                    {"details": {"guest_disk_gib": 48}},
                    {"details": {"guest_disk_gib": 26}},
                    {"details": {}},
                ]
            ),
            26 * strix_pilot.GIB,
        )
        for bad in (True, 25, 49, "48"):
            with (
                self.subTest(bad=bad),
                self.assertRaises(strix_pilot.CapacityUnavailable),
            ):
                strix_pilot.occupied_disk_extra([{"details": {"guest_disk_gib": bad}}])

    def test_platform_overlay_reserve_rejects_one_byte_short(self):
        required = strix_pilot.SINGLE_DISK_RESERVE + 24 * strix_pilot.GIB
        self.assertEqual(
            strix_pilot.reserve_guest_disk(set(), required, 24 * strix_pilot.GIB),
            strix_pilot.SINGLE_DISK_RESERVE,
        )
        with self.assertRaises(strix_pilot.CapacityUnavailable):
            strix_pilot.reserve_guest_disk(set(), required - 1, 24 * strix_pilot.GIB)


class DirectRoutingTest(unittest.TestCase):
    def setUp(self):
        flags = TemporaryDirectory()
        self.addCleanup(flags.cleanup)
        for name in ("LIGHT_SLOT_FLAG", "THIRD_SLOT_FLAG", "MIXED_SLOT_FLAG"):
            self.enterContext(patch.object(strix_pilot, name, Path(flags.name) / name))
        self.quota_delay = strix_pilot.github_rate_limit_delay
        quota = patch.object(strix_pilot, "github_rate_limit_delay", return_value=0)
        quota.start()
        self.addCleanup(quota.stop)
        self.route = Route("newdarwindev/runspindle-host", 100, 200, "a" * 40)
        self.attempt = Attempt(self.route, 300, 1, "b" * 40, self.route.workflow_blob)
        repository = {"id": 100, "full_name": self.route.repository, "private": False}
        self.run = {
            "id": 300,
            "workflow_id": 200,
            "event": "push",
            "status": "queued",
            "head_branch": "ci/pilot",
            "head_sha": self.attempt.sha,
            "run_attempt": 1,
            "path": ".github/workflows/validation.yml",
            "repository": repository,
            "head_repository": repository,
            "actor": {"id": 42},
            "triggering_actor": {"id": 42},
        }
        self.job = {
            "id": 401,
            "name": "validation / component",
            "status": "queued",
            "runner_id": 0,
            "run_id": 300,
            "run_attempt": 1,
            "head_sha": self.attempt.sha,
            "labels": ["runspindle-strix-direct-300-1-component"],
        }

    def read(self, method, path):
        self.assertEqual(method, "GET")
        if "/attempts/1/jobs?" in path:
            return {"total_count": 1, "jobs": [self.job]}
        if "/contents/" in path:
            self.assertIn(self.route.workflow_path, path)
            return {"type": "file", "sha": self.route.workflow_blob}
        return self.run

    def test_queue_discovery_preserves_low_quota(self):
        core = {"remaining": 320, "reset": int(time.time()) + 120}
        with (
            patch.object(strix_pilot, "github_rate_limit_delay", self.quota_delay),
            patch.object(
                strix_pilot, "api", return_value={"resources": {"core": core}}
            ) as api,
            patch.object(strix_pilot, "queue_listing_api") as listing,
        ):
            self.assertIsNone(strix_pilot.next_queued_job([self.route], 0))
            api.assert_called_once_with("GET", "/rate_limit")
            listing.assert_not_called()
            core["remaining"] = 321
            self.assertEqual(self.quota_delay(0, reserve=320), 0)

    def test_only_approved_push_actor_and_exact_single_label(self):
        observed = direct_routing.queued_jobs(
            self.read, self.route, 300, actor_ids={42}
        )
        self.assertEqual(observed, (self.attempt, [self.job]))
        with self.assertRaisesRegex(RoutingError, "actor"):
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={43})
        self.job["labels"].append("self-hosted")
        with self.assertRaisesRegex(RoutingError, "identity or label"):
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})

    def test_contracts_and_rust_ci_use_exact_owner_scoped_direct_lanes(self):
        cases = (
            (
                *github_jobs.RUNSPINDLE_CONTRACTS,
                1456485871,
                "contracts",
                "95b12752120eafbe02935205d36c5ee44087685c",
                "scaffold-structure",
            ),
            (
                *github_jobs.CORE_RUST_CI,
                1456479093,
                "rust-ci",
                "5f2f6b29acff1bd1ece851e2fd3d72cfc9f0e974",
                "component-contracts",
            ),
        )
        for repo, workflow_id, repo_id, path, blob, job_name in cases:
            with self.subTest(repo=repo, workflow=path):
                self.route = Route(repo, repo_id, workflow_id, blob)
                self.attempt = Attempt(self.route, 300, 1, "b" * 40, blob)
                repository = {"id": repo_id, "full_name": repo, "private": False}
                self.run.update(
                    id=300,
                    workflow_id=workflow_id,
                    event="push",
                    status="queued",
                    head_branch="main",
                    head_sha=self.attempt.sha,
                    run_attempt=1,
                    path=f".github/workflows/{path}.yml",
                    repository=repository,
                    head_repository=repository,
                )
                self.job.update(
                    id=401,
                    name=job_name,
                    status="queued",
                    runner_id=0,
                    run_id=300,
                    run_attempt=1,
                    head_sha=self.attempt.sha,
                    labels=[f"runspindle-strix-direct-300-1-{job_name}"],
                )
                self.assertEqual(self.route.events, ("push", "workflow_dispatch"))
                self.assertTrue(self.route.accepts_source("push", "main"))
                self.assertTrue(self.route.accepts_source("workflow_dispatch", "main"))
                self.assertFalse(
                    self.route.accepts_source("workflow_dispatch", "ci/unreviewed")
                )
                _, jobs = direct_routing.queued_jobs(
                    self.read, self.route, 300, actor_ids={42}
                )
                self.assertEqual(jobs, [self.job])
                self.run["event"] = "workflow_dispatch"
                _, jobs = direct_routing.queued_jobs(
                    self.read, self.route, 300, actor_ids={42}
                )
                self.assertEqual(jobs, [self.job])
                self.run["event"] = "push"
                self.job["labels"] = [
                    "self-hosted",
                    "linux",
                    "x64",
                    "runspindle-isolated",
                    "strix",
                ]
                with self.assertRaisesRegex(RoutingError, "identity or label"):
                    direct_routing.queued_jobs(
                        self.read, self.route, 300, actor_ids={42}
                    )

    def test_system_and_orchestration_acceptance_workflows_stay_out_of_direct_lanes(
        self,
    ):
        self.assertNotIn(
            ("newdarwindev/runspindle", 417170494), github_jobs.EXTRA_DIRECT_LANES
        )
        self.assertNotIn(
            ("newdarwindev/runspindle-core", 417164243), github_jobs.EXTRA_DIRECT_LANES
        )

    def test_statusline_route_requires_owner_push_exact_blob_and_single_job(self):
        repo = github_jobs.STATUSLINE
        repo_id = github_jobs.STATUSLINE_REPOSITORY_ID
        workflow = github_jobs.STATUSLINE_WORKFLOW_ID
        blob = github_jobs.STATUSLINE_WORKFLOW_BLOB
        self.route = Route(repo, repo_id, workflow, blob)
        repository = {"id": repo_id, "full_name": repo, "private": False}
        self.run.update(
            path=self.route.workflow_path,
            workflow_id=workflow,
            head_branch="main",
            repository=repository,
            head_repository=repository,
        )
        self.job.update(
            name="statusline-test",
            labels=["runspindle-strix-direct-300-1-statusline-test"],
        )
        _, queued = direct_routing.queued_jobs(
            self.read, self.route, 300, actor_ids={42}
        )
        self.assertEqual(queued, [self.job])
        for event, branch in (("pull_request", "main"), ("push", "ci/untested")):
            with patch.dict(self.run, event=event, head_branch=branch):
                with self.assertRaisesRegex(RoutingError, "approved route"):
                    direct_routing.queued_jobs(
                        self.read, self.route, 300, actor_ids={42}
                    )
        with self.assertRaisesRegex(RoutingError, "actor"):
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={43})
        with patch.dict(self.job, name="unreviewed"):
            with self.assertRaisesRegex(RoutingError, "job inventory"):
                direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})
        for rejected in (
            (repo_id + 1, workflow, blob),
            (repo_id, workflow + 1, blob),
            (repo_id, workflow, "a" * 40),
        ):
            with self.assertRaisesRegex(RoutingError, "unreviewed status-line"):
                Route(repo, *rejected)

    def test_workbench_route_pins_source_jobs_and_registration(self):
        repo = github_jobs.WORKBENCH
        repo_id = github_jobs.WORKBENCH_REPOSITORY_ID
        workflow = github_jobs.WORKBENCH_WORKFLOW_ID
        self.route = Route(repo, repo_id, workflow, "a" * 40)
        repository = {"id": repo_id, "full_name": repo, "private": False}
        self.run.update(
            path=self.route.workflow_path,
            workflow_id=workflow,
            head_branch="feat/lima-remote-desktop",
            repository=repository,
            head_repository=repository,
        )
        for name in ("record", "publish"):
            self.job.update(
                name=name, labels=[f"runspindle-strix-direct-300-1-workbench-{name}"]
            )
            _, queued = direct_routing.queued_jobs(
                self.read, self.route, 300, actor_ids={42}
            )
            self.assertEqual(queued, [self.job])
        for event, branch in (
            ("pull_request", "feat/lima-remote-desktop"),
            ("push", "main"),
        ):
            with self.subTest(event=event, branch=branch):
                self.run.update(event=event, head_branch=branch)
                with self.assertRaisesRegex(RoutingError, "approved route"):
                    direct_routing.queued_jobs(
                        self.read, self.route, 300, actor_ids={42}
                    )
        with self.assertRaisesRegex(RoutingError, "unreviewed Workbench"):
            Route(repo, repo_id, workflow + 1, "a" * 40)

    def test_console_routes_keep_workflow_job_branch_and_blob_bound(self):
        for workflow_id, (suffix, name, digest) in CONSOLE_LANES.items():
            with self.subTest(suffix=suffix):
                self.route = Route(CONSOLE, 1456481885, workflow_id, digest)
                repository = {"id": 1456481885, "full_name": CONSOLE, "private": False}
                self.run.update(
                    workflow_id=workflow_id,
                    path=self.route.workflow_path,
                    head_repository=repository,
                    repository=repository,
                    head_branch="ci/console-strix-test",
                )
                self.job.update(
                    name=name, labels=[f"runspindle-strix-direct-300-1-{suffix}"]
                )
                attempt, jobs = direct_routing.queued_jobs(
                    self.read, self.route, 300, actor_ids={42}
                )
                self.assertEqual((attempt.workflow_blob, jobs), (digest, [self.job]))
                self.run["head_branch"] = "ci/unrelated"
                with self.assertRaisesRegex(RoutingError, "approved route"):
                    direct_routing.queued_jobs(
                        self.read, self.route, 300, actor_ids={42}
                    )
                self.run["head_branch"] = "main"
                self.job["name"] = "validation / quality"
                with self.assertRaisesRegex(RoutingError, "job inventory"):
                    direct_routing.queued_jobs(
                        self.read, self.route, 300, actor_ids={42}
                    )
                with self.assertRaisesRegex(RoutingError, "unreviewed Console lane"):
                    Route(CONSOLE, 1456481885, workflow_id, "e" * 40)

    def test_console_routes_can_coexist_with_validation(self):
        validation = dict(
            repository=CONSOLE,
            repository_id=1456481885,
            workflow_id=417698593,
            workflow_blob="dcd890f5ade00e4c9a77cf511d6cedac38303597",
        )
        lanes = [
            validation | {"workflow_id": workflow_id, "workflow_blob": lane[2]}
            for workflow_id, lane in CONSOLE_LANES.items()
        ]
        with TemporaryDirectory() as directory:
            config = Path(directory) / "routes.json"
            config.write_text(json.dumps([validation, *lanes]))
            routes = strix_pilot.load_routes(config)
            self.assertEqual(len(routes), 3)
            self.assertEqual(len({route.workflow_path for route in routes}), 3)
            config.write_text(json.dumps([validation, *lanes, lanes[0]]))
            with self.assertRaisesRegex(ValueError, "unique"):
                strix_pilot.load_routes(config)

    def test_host_focused_routes_require_exact_workflow_job_and_source(self):
        for workflow_id, workflow, job in (
            (417164779, "host-ci", "scaffold-structure"),
            (417164777, "adapter-test", "synthetic-lifecycle"),
        ):
            with self.subTest(workflow=workflow):
                self.route = Route(
                    self.route.repository,
                    1456479612,
                    workflow_id,
                    HOST_LANES[workflow_id][2],
                )
                for field in ("repository", "head_repository"):
                    self.run[field] = self.run[field] | {"id": self.route.repository_id}
                with self.assertRaisesRegex(RoutingError, "unreviewed Host lane"):
                    Route(
                        self.route.repository,
                        self.route.repository_id,
                        workflow_id,
                        "a" * 40,
                    )
                self.run.update(
                    workflow_id=workflow_id,
                    path=f".github/workflows/{workflow}.yml",
                    event="workflow_dispatch",
                    head_branch="qualify/host-scaffold-adapter",
                )
                self.job.update(
                    name=job, labels=[f"runspindle-strix-direct-300-1-{job}"]
                )
                _, jobs = direct_routing.queued_jobs(
                    self.read, self.route, 300, actor_ids={42}
                )
                self.assertEqual(jobs, [self.job])
                self.run.update(event="push", head_branch="main")
                _, jobs = direct_routing.queued_jobs(
                    self.read, self.route, 300, actor_ids={42}
                )
                self.assertEqual(jobs, [self.job])
                with patch.dict(self.run, head_branch="ci/unreviewed"):
                    with self.assertRaisesRegex(RoutingError, "approved route"):
                        direct_routing.queued_jobs(
                            self.read, self.route, 300, actor_ids={42}
                        )
                with patch.dict(self.job, name="validation / rust"):
                    with self.assertRaisesRegex(RoutingError, "job inventory"):
                        direct_routing.queued_jobs(
                            self.read, self.route, 300, actor_ids={42}
                        )

    def test_watcher_discovers_host_dispatch_alongside_validation(self):
        primary = Route(
            self.route.repository,
            1456479612,
            self.route.workflow_id,
            self.route.workflow_blob,
        )
        focused = Route(
            primary.repository,
            primary.repository_id,
            417164779,
            HOST_LANES[417164779][2],
        )
        rows = [asdict(primary), asdict(focused)]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "routes.json"
            path.write_text(json.dumps(rows))
            routes = strix_pilot.load_routes(path)
            self.assertEqual(routes, [primary, focused])
            path.write_text(json.dumps(rows + [rows[1]]))
            with self.assertRaisesRegex(ValueError, "unique"):
                strix_pilot.load_routes(path)

        def listing(_api, path, field, filters):
            self.assertIn("/workflows/417164779/runs", path)
            self.assertEqual(field, "workflow_runs")
            if filters == {"event": "workflow_dispatch", "status": "pending"}:
                return [{"id": 300}]
            return []

        with (
            patch.object(strix_pilot, "inventory", side_effect=listing),
            patch.object(
                strix_pilot, "queued_jobs", return_value=(self.attempt, [self.job])
            ) as observe,
        ):
            self.assertEqual(strix_pilot.next_queued_job(routes, 1), (1, 300, 401))
            self.assertEqual(observe.call_args.args[1:3], (focused, 300))

    def test_tether_lanes_bind_owner_and_exact_workflow_identity(self):
        cases = (
            (
                417165903,
                "tether-ci",
                "tether-ci / upstream",
                "654e7ea6354aa789b9f01d9a487ff2d038f2f8bc",
            ),
            (
                417165902,
                "mirror-test",
                "mirror-test / disposable",
                "fa5b5a0c1b73ef8367f78b2c614a6e58edcc79ef",
            ),
        )
        for workflow_id, suffix, name, blob in cases:
            with self.subTest(workflow=suffix):
                self.route = Route(github_jobs.TETHER, 1456480763, workflow_id, blob)
                repository = {
                    "id": 1456480763,
                    "full_name": github_jobs.TETHER,
                    "private": False,
                }
                self.run.update(
                    workflow_id=workflow_id,
                    path=f".github/workflows/{suffix}.yml",
                    event="push",
                    head_branch="ci/tether-lanes-proof",
                    repository=repository,
                    head_repository=repository,
                )
                self.job.update(
                    name=name, labels=[f"runspindle-strix-direct-300-1-{suffix}"]
                )
                _, jobs = direct_routing.queued_jobs(
                    self.read, self.route, 300, actor_ids={42}
                )
                self.assertEqual(jobs, [self.job])
                for field, bad in (
                    ("event", "pull_request"),
                    ("head_branch", "ci/unreviewed"),
                    ("path", ".github/workflows/validation.yml"),
                    ("triggering_actor", {"id": 43}),
                ):
                    with (
                        patch.dict(self.run, {field: bad}),
                        self.assertRaises(RoutingError),
                    ):
                        direct_routing.queued_jobs(
                            self.read, self.route, 300, actor_ids={42}
                        )
                with self.assertRaisesRegex(RoutingError, "unreviewed Tether lane"):
                    Route(github_jobs.TETHER, 1456480763, workflow_id, "b" * 40)
                with (
                    patch.dict(self.job, {"name": "validation / quality"}),
                    self.assertRaises(RoutingError),
                ):
                    direct_routing.queued_jobs(
                        self.read, self.route, 300, actor_ids={42}
                    )

    def test_platform_followup_is_exact_main_workflow_run(self):
        self.route = Route(PLATFORM, 1456482803, PLATFORM_CI_WORKFLOW, PLATFORM_CI_BLOB)
        source = {"id": 1456482803, "full_name": PLATFORM, "private": False}
        self.run.update(
            workflow_id=PLATFORM_CI_WORKFLOW,
            path=".github/workflows/platform-ci.yml",
            event="workflow_run",
            head_branch="main",
            repository=source,
            head_repository=source,
        )
        name = "scaffold-structure"
        self.job.update(name=name, labels=[f"runspindle-strix-direct-300-1-{name}"])
        _, jobs = direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})
        self.assertEqual(jobs, [self.job])
        for overrides in (
            {"head_branch": "ci/not-main"},
            {"event": "push"},
            {"path": ".github/workflows/validation.yml"},
        ):
            with patch.dict(self.run, overrides):
                with self.assertRaisesRegex(RoutingError, "approved route"):
                    direct_routing.queued_jobs(
                        self.read, self.route, 300, actor_ids={42}
                    )
        with self.assertRaisesRegex(RoutingError, "unreviewed Platform"):
            Route(PLATFORM, 1456482803, PLATFORM_CI_WORKFLOW, "a" * 40)
        with self.assertRaisesRegex(RoutingError, "actor"):
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={43})

    def test_video_qualification_requires_exact_manual_main_run_and_label(self):
        self.route = Route(
            github_jobs.VIDEO,
            github_jobs.VIDEO_REPOSITORY_ID,
            github_jobs.VIDEO_WORKFLOW_ID,
            github_jobs.VIDEO_WORKFLOW_BLOB,
        )
        source = {
            "id": github_jobs.VIDEO_REPOSITORY_ID,
            "full_name": github_jobs.VIDEO,
            "private": False,
        }
        self.run.update(
            workflow_id=github_jobs.VIDEO_WORKFLOW_ID,
            path=self.route.workflow_path,
            event="workflow_dispatch",
            head_branch="main",
            repository=source,
            head_repository=source,
        )
        self.job.update(
            name="strix-linux-x64",
            labels=["runspindle-strix-direct-300-1-strix-linux-x64"],
        )
        self.assertEqual(
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})[1],
            [self.job],
        )
        for overrides in (
            {"head_branch": "ci/unreviewed"},
            {"event": "push"},
            {"path": ".github/workflows/validation.yml"},
        ):
            with patch.dict(self.run, overrides), self.assertRaises(RoutingError):
                direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})
        with (
            patch.dict(self.job, {"labels": ["self-hosted", "linux", "x64"]}),
            self.assertRaises(RoutingError),
        ):
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})
        with self.assertRaisesRegex(RoutingError, "unreviewed video qualification"):
            Route(
                github_jobs.VIDEO,
                github_jobs.VIDEO_REPOSITORY_ID,
                github_jobs.VIDEO_WORKFLOW_ID,
                "a" * 40,
            )

    def test_browser_gateway_requires_exact_main_push_and_label(self):
        repo = "newdarwindev/runspindle-browser"
        workflow = 417165284
        blob = "938126a35011484c886d5ef763ee82b5d6780e22"
        self.route = Route(repo, 1456480210, workflow, blob)
        source = {"id": 1456480210, "full_name": repo, "private": False}
        self.run.update(
            workflow_id=workflow,
            path=self.route.workflow_path,
            head_branch="main",
            repository=source,
            head_repository=source,
        )
        self.job.update(
            name="acceptance-blocked",
            labels=["runspindle-strix-direct-300-1-acceptance-blocked"],
        )
        self.assertEqual(
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})[1],
            [self.job],
        )
        for overrides in (
            {"event": "workflow_dispatch"},
            {"head_branch": "ci/unreviewed"},
            {"path": ".github/workflows/validation.yml"},
        ):
            with patch.dict(self.run, overrides), self.assertRaises(RoutingError):
                direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})
        with (
            patch.dict(self.job, {"labels": ["self-hosted", "linux", "x64"]}),
            self.assertRaises(RoutingError),
        ):
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})
        with self.assertRaisesRegex(RoutingError, "unreviewed extra direct lane"):
            Route(repo, 1456480210, workflow, "a" * 40)

    def test_partial_rerun_accepts_inherited_completed_siblings_only(self):
        attempt = Attempt(
            self.route, 300, 2, self.attempt.sha, self.route.workflow_blob
        )
        queued = self.job | {
            "run_attempt": 2,
            "labels": ["runspindle-strix-direct-300-2-component"],
        }
        sibling = queued | {
            "id": 402,
            "name": "validation / quality",
            "status": "completed",
            "labels": ["runspindle-strix-direct-300-1-quality"],
        }
        with (
            patch.object(direct_routing, "observe_push", return_value=attempt),
            patch.object(direct_routing, "inventory", return_value=[queued, sibling]),
        ):
            self.assertEqual(
                direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42}),
                (attempt, [queued]),
            )
            sibling["status"] = "queued"
            with self.assertRaisesRegex(RoutingError, "identity or label"):
                direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})

    def test_attempt_race_is_rechecked_at_admission(self):
        changed = Attempt(
            self.route, 300, 2, self.attempt.sha, self.route.workflow_blob
        )
        with (
            patch.object(
                direct_routing, "observe_push", side_effect=[self.attempt, changed]
            ),
            patch.object(direct_routing, "inventory", return_value=[self.job]),
            self.assertRaisesRegex(
                RoutingError, "attempt changed during job admission"
            ),
        ):
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42})
        with (
            patch.object(
                direct_routing, "observe_push", return_value=self.attempt
            ) as observe,
            patch.object(direct_routing, "inventory", return_value=[self.job]),
        ):
            self.assertEqual(
                direct_routing.queued_jobs(
                    self.read,
                    self.route,
                    300,
                    actor_ids={42},
                    confirm_attempt=False,
                ),
                (self.attempt, [self.job]),
            )
            observe.assert_called_once()

    def test_rate_limit_does_not_end_registered_job_observation(self):
        terminal = self.job | {
            "status": "completed",
            "conclusion": "success",
            "runner_id": 52,
            "runner_name": "runner",
        }
        with (
            patch.object(
                strix_pilot,
                "api",
                side_effect=[
                    strix_pilot.GitHubRateLimited("limited"),
                    (terminal, None),
                ],
            ),
            patch.object(strix_pilot.time, "sleep") as pause,
        ):
            result = strix_pilot.observe_result(
                self.route.repository, 300, self.job, 52, "runner", 120
            )
        self.assertEqual(result["conclusion"], "success")
        pause.assert_called_once_with(60)

    def test_quota_pause_can_recover_after_the_normal_observation_deadline(self):
        terminal = self.job | {
            "status": "completed",
            "conclusion": "success",
            "runner_id": 52,
            "runner_name": "runner",
        }
        clock = [100]

        def sleep(seconds):
            clock[0] += seconds

        with (
            patch.object(
                strix_pilot,
                "api",
                side_effect=[
                    strix_pilot.GitHubRateLimited("limited"),
                    (terminal, None),
                ],
            ),
            patch.object(strix_pilot.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(strix_pilot.time, "sleep", side_effect=sleep),
        ):
            report = strix_pilot.observe_result(
                self.route.repository,
                300,
                self.job,
                52,
                "runner",
                30,
                quota_deadline=180,
            )
        self.assertEqual(report["conclusion"], "success")
        self.assertEqual(clock[0], 160)

    def test_quota_pause_stops_at_the_guest_observation_deadline(self):
        clock = [100]

        def sleep(seconds):
            clock[0] += seconds

        with (
            patch.object(
                strix_pilot, "api", side_effect=strix_pilot.GitHubRateLimited("limited")
            ),
            patch.object(strix_pilot.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(strix_pilot.time, "sleep", side_effect=sleep),
            self.assertRaises(TimeoutError),
        ):
            strix_pilot.observe_result(
                self.route.repository,
                300,
                self.job,
                52,
                "runner",
                30,
                quota_deadline=170,
            )
        self.assertEqual(clock[0], 170)

    def test_registered_job_observation_revalidates_unchanged_status(self):
        running = self.job | {"status": "in_progress", "runner_id": 52}
        terminal = running | {
            "status": "completed",
            "conclusion": "success",
            "runner_name": "runner",
        }
        with (
            patch.object(
                strix_pilot,
                "api",
                side_effect=[
                    (running, '"job-v1"'),
                    (None, None),
                    (terminal, '"job-v2"'),
                ],
            ) as github,
            patch.object(strix_pilot.time, "sleep") as pause,
        ):
            result = strix_pilot.observe_result(
                self.route.repository, 300, self.job, 52, "runner", 120
            )
        self.assertEqual(result["conclusion"], "success")
        self.assertEqual(
            [call.kwargs["etag"] for call in github.call_args_list],
            [None, '"job-v1"', '"job-v1"'],
        )
        self.assertEqual([call.args[0] for call in pause.call_args_list], [5, 5])

    def test_dashboard_tracks_verified_steps_with_existing_requests(self):
        job = self.job | {
            "status": "in_progress",
            "runner_id": 52,
            "runner_name": "runner",
        }
        build = job | {"steps": [{"name": "Build", "status": "in_progress"}]}
        test = job | {"steps": [{"name": "Test", "status": "in_progress"}]}
        terminal = job | {"status": "completed", "conclusion": "cancelled"}
        replies = [
            (job, None),
            (build, '"b"'),
            (test, '"t"'),
            (None, None),
            strix_pilot.GitHubUnavailable("offline"),
            (terminal, None),
        ]
        record = Mock()
        with (
            patch.object(strix_pilot, "api", side_effect=replies) as github,
            patch.object(strix_pilot.time, "sleep"),
        ):
            strix_pilot.observe_result(
                self.route.repository,
                300,
                self.job,
                52,
                "runner",
                120,
                report_status=record,
            )
        self.assertEqual(github.call_count, len(replies))
        rows = [call.args[0] for call in record.call_args_list]
        self.assertEqual(
            [(row["step"] or {}).get("name") for row in rows],
            [None, "Build", "Test", "Test", None],
        )
        self.assertEqual(rows[-1]["conclusion"], "cancelled")

    def test_listener_stays_offline_if_identity_cannot_be_saved(self):
        record = Mock(side_effect=OSError("ledger unavailable"))
        with (
            patch.object(direct_routing, "configure", return_value=52),
            patch.object(direct_routing, "start_listener") as listen,
        ):
            with self.assertRaises(OSError):
                direct_routing.enroll_job(
                    self.read,
                    Mock(),
                    Mock(),
                    self.route,
                    300,
                    401,
                    "runspindle-fleet-" + "f" * 32,
                    actor_ids={42},
                    verify_guest=Mock(),
                    record_runner=record,
                )
            record.assert_called_once_with(52)
            listen.assert_not_called()

    def test_registration_guard_covers_runner_id_write_and_releases_before_listener(
        self,
    ):
        actions = []

        @contextmanager
        def guard():
            actions.append("lock")
            yield
            actions.append("unlock")

        def configure(*args, **kwargs):
            actions.append("configure")
            return 52

        with (
            patch.object(direct_routing, "configure", side_effect=configure),
            patch.object(
                direct_routing,
                "start_listener",
                side_effect=lambda *a, **k: actions.append("listen"),
            ),
        ):
            direct_routing.enroll_job(
                self.read,
                Mock(),
                Mock(),
                self.route,
                300,
                401,
                "runspindle-fleet-" + "f" * 32,
                actor_ids={42},
                verify_guest=Mock(),
                record_runner=lambda value: actions.append(value),
                registration_guard=guard,
            )
        self.assertEqual(actions, ["lock", "configure", 52, "unlock", "listen"])

    def test_additional_workflow_revision_is_bound_to_attempt(self):
        route = Route(self.route.repository, 100, 200, "a" * 40, ["b" * 40])

        def read(method, path):
            if "/contents/" in path:
                return {"type": "file", "sha": "b" * 40}
            return self.read(method, path)

        attempt, jobs = direct_routing.queued_jobs(read, route, 300, actor_ids={42})
        self.assertEqual(attempt.workflow_blob, "b" * 40)
        self.assertEqual(jobs, [self.job])
        with self.assertRaisesRegex(RoutingError, "approved revision"):
            direct_routing.queued_jobs(read, self.route, 300, actor_ids={42})

    def test_watch_after_restart_resumes_after_last_reconciled_repository(self):
        path = Path("routes.json")
        routes = [self.route, Route(LAB, 101, 201, "c" * 40)]
        stopping = Event()

        def observe(approved, cursor):
            self.assertEqual(approved, routes)
            self.assertEqual(cursor, 1)
            stopping.set()
            return None

        with (
            patch.object(strix_pilot, "run"),
            patch.object(strix_pilot, "load_routes", return_value=routes),
            patch.object(
                strix_pilot,
                "last_direct_route",
                return_value=(self.route.repository, None),
            ),
            patch.object(
                strix_pilot, "next_queued_job", side_effect=observe
            ) as next_job,
        ):
            self.assertEqual(strix_pilot.watch(path, stopping), 0)
            next_job.assert_called_once()

    def test_watch_resumes_after_the_exact_console_workflow(self):
        validation = Route(CONSOLE, 1456481885, 417698593, "d" * 40)
        lanes = [
            Route(CONSOLE, 1456481885, workflow_id, lane[2])
            for workflow_id, lane in CONSOLE_LANES.items()
        ]
        routes = [validation, *lanes, self.route]
        stopping = Event()

        def observe(approved, cursor):
            self.assertEqual(approved, routes)
            self.assertEqual(cursor, 2)
            stopping.set()
            return None

        with (
            patch.object(strix_pilot, "run"),
            patch.object(strix_pilot, "load_routes", return_value=routes),
            patch.object(
                strix_pilot,
                "last_direct_route",
                return_value=(CONSOLE, lanes[0].workflow_id),
            ),
            patch.object(strix_pilot, "next_queued_job", side_effect=observe),
        ):
            self.assertEqual(strix_pilot.watch(Path("routes.json"), stopping), 0)

    def test_watch_scans_immediately_after_completed_and_deferred_jobs(self):
        stopping = Mock(wraps=Event())
        first = (0, 700, 900)

        def next_job(*_):
            if dispatch.called:
                stopping.set()
                return None
            return first

        with (
            patch.object(strix_pilot, "run", return_value=set()),
            patch.object(strix_pilot, "load_routes", return_value=[self.route]),
            patch.object(strix_pilot, "last_direct_route", return_value=(None, None)),
            patch.object(strix_pilot, "next_queued_job", side_effect=next_job),
            patch.object(
                strix_pilot,
                "run_parallel",
                return_value=(
                    {0, strix_pilot.CAPACITY_DEFERRED},
                    (self.route.repository, self.route.workflow_id),
                ),
            ) as dispatch,
        ):
            self.assertEqual(strix_pilot.watch(Path("routes.json"), stopping), 0)
            dispatch.assert_called_once()
            stopping.wait.assert_not_called()

    def test_pending_run_admits_only_materialized_queued_jobs(self):
        self.run["status"] = "pending"
        observed = direct_routing.queued_jobs(
            self.read, self.route, 300, actor_ids={42}
        )
        self.assertEqual(observed, (self.attempt, [self.job]))
        self.job["status"] = "pending"
        self.assertEqual(
            direct_routing.queued_jobs(self.read, self.route, 300, actor_ids={42}),
            (self.attempt, []),
        )

    def test_lab_and_next_admit_only_their_verify_job_and_visibility(self):
        for repository, private in ((LAB, False), (NEXT, True)):
            with self.subTest(repository=repository):
                self.route = Route(repository, 100, 200, "a" * 40)
                attempt = Attempt(
                    self.route, 300, 1, "b" * 40, self.route.workflow_blob
                )
                source = {"id": 100, "full_name": repository, "private": private}
                self.run.update(
                    path=self.route.workflow_path,
                    repository=source,
                    head_repository=source,
                )
                self.job.update(
                    name="verify", labels=["runspindle-strix-direct-300-1-verify"]
                )
                self.assertEqual(
                    direct_routing.queued_jobs(
                        self.read, self.route, 300, actor_ids={42}
                    ),
                    (attempt, [self.job]),
                )
                self.run["head_repository"] = source | {"private": not private}
                with self.assertRaisesRegex(RoutingError, "source repository identity"):
                    direct_routing.queued_jobs(
                        self.read, self.route, 300, actor_ids={42}
                    )

    def test_cleanup_waits_for_busy_runner_then_proves_exact_removal(self):
        repo = self.route.repository
        name = "runspindle-fleet-" + "f" * 32
        (label,) = self.job["labels"]
        runner = {
            "id": 52,
            "name": name,
            "status": "offline",
            "busy": True,
            "labels": [{"name": label, "type": "custom"}],
        }
        inventory = {"total_count": 1, "runners": [runner]}
        with patch.object(strix_pilot, "api", return_value=inventory) as github:
            with self.assertRaises(strix_pilot.RunnerCleanupPending):
                strix_pilot.remove_owned_runner(repo, name, label, 52)
            self.assertTrue(
                all(call.args[0] == "GET" for call in github.call_args_list)
            )
        runner["busy"] = False
        with patch.object(
            strix_pilot,
            "api",
            side_effect=[
                inventory,
                None,
                {"total_count": 0, "runners": []},
            ],
        ) as github:
            strix_pilot.remove_owned_runner(repo, name, label, 52)
            self.assertEqual(
                github.call_args_list[1].args,
                (
                    "DELETE",
                    f"/repos/{repo}/actions/runners/52",
                    204,
                ),
            )

    def test_queue_rotates_repositories_and_picks_oldest_eligible_run(self):
        routes = [self.route, Route(LAB, 101, 201, "c" * 40)]
        with (
            patch.object(
                strix_pilot, "inventory", return_value=[{"id": 800}, {"id": 700}]
            ),
            patch.object(
                strix_pilot,
                "queued_jobs",
                return_value=(
                    self.attempt,
                    [{"id": 901}, {"id": 900}],
                ),
            ) as jobs,
        ):
            self.assertEqual(strix_pilot.next_queued_job(routes, 1), (1, 700, 900))
            jobs.assert_called_once_with(
                strix_pilot.discovery_api,
                routes[1],
                700,
                actor_ids={strix_pilot.OWNER},
                confirm_attempt=False,
            )

    def test_discovery_caches_workflow_identity_and_refreshes_run_state(self):
        path = f"/repos/{self.route.repository}/contents/{self.route.workflow_path}"
        pinned = f"{path}?ref={'a' * 40}"
        run = f"/repos/{self.route.repository}/actions/runs/700"
        with patch.object(
            strix_pilot,
            "api",
            side_effect=[
                {"type": "file", "sha": "b" * 40},
                (
                    {"status": "queued", "actor": {"id": 42, "login": "owner"}},
                    '"run-v1"',
                ),
                (None, None),
                ({"status": "in_progress"}, None),
            ],
        ) as github:
            self.assertEqual(strix_pilot.discovery_api("GET", pinned)["sha"], "b" * 40)
            self.assertEqual(strix_pilot.discovery_api("GET", run)["status"], "queued")
            self.assertEqual(strix_pilot.discovery_api("GET", pinned)["sha"], "b" * 40)
            self.assertEqual(strix_pilot.discovery_api("GET", run)["actor"], {"id": 42})
            self.assertEqual(
                strix_pilot.discovery_api("GET", run)["status"], "in_progress"
            )
            self.assertEqual(
                [call.args[1] for call in github.call_args_list],
                [pinned, run, run, run],
            )
            self.assertEqual(github.call_args_list[2].kwargs["etag"], '"run-v1"')

    def test_discovery_revalidates_attempt_jobs_and_keeps_routing_fields(self):
        path = f"/repos/{self.route.repository}/actions/runs/700/attempts/1/jobs?per_page=100&page=1"
        job = dict.fromkeys(strix_pilot._DISCOVERY_JOB_FIELDS)
        job.update(id=900, labels=["dedicated"], status="queued")
        payload = {"total_count": 1, "jobs": [dict(job, steps=[{"name": "checkout"}])]}
        with (
            patch.object(
                strix_pilot, "_queue_listing_cache", strix_pilot.OrderedDict()
            ),
            patch.object(
                strix_pilot,
                "api",
                side_effect=[
                    (payload, '"jobs-v1"'),
                    (None, None),
                ],
            ) as github,
        ):
            self.assertEqual(
                strix_pilot.discovery_api("GET", path),
                {
                    "total_count": 1,
                    "jobs": [job],
                },
            )
            self.assertEqual(strix_pilot.discovery_api("GET", path)["jobs"], [job])
            self.assertEqual(github.call_args.kwargs["etag"], '"jobs-v1"')

    def test_queue_finds_recent_push_after_incomplete_status_index(self):
        with (
            patch.object(
                strix_pilot, "inventory", side_effect=RoutingError("incomplete")
            ),
            patch.object(
                strix_pilot,
                "queue_listing_api",
                return_value={
                    "workflow_runs": [
                        {"id": 700, "event": "push", "status": "queued"},
                    ]
                },
            ),
            patch.object(
                strix_pilot, "queued_jobs", return_value=(self.attempt, [{"id": 900}])
            ),
        ):
            self.assertEqual(
                strix_pilot.next_queued_job([self.route], 0), (0, 700, 900)
            )

    def test_queue_finds_recent_push_missing_from_status_index(self):
        with (
            patch.object(strix_pilot, "inventory", return_value=[{"id": 698}]),
            patch.object(
                strix_pilot,
                "queue_listing_api",
                return_value={
                    "workflow_runs": [
                        {"id": 698, "event": "push", "status": "in_progress"},
                        {"id": 699, "event": "pull_request", "status": "queued"},
                        {"id": 700, "event": "push", "status": "queued"},
                        {"id": 701, "event": "push", "status": "completed"},
                    ]
                },
            ),
            patch.object(
                strix_pilot,
                "queued_jobs",
                side_effect=[
                    (self.attempt, []),
                    (self.attempt, [{"id": 900}]),
                ],
            ) as jobs,
        ):
            self.assertEqual(
                strix_pilot.next_queued_job([self.route], 0), (0, 700, 900)
            )
            self.assertEqual([args.args[2] for args in jobs.call_args_list], [698, 700])

    def test_second_candidate_excludes_first_job_in_same_repository(self):
        with (
            patch.object(strix_pilot, "inventory", return_value=[{"id": 700}]),
            patch.object(
                strix_pilot,
                "queued_jobs",
                return_value=(
                    self.attempt,
                    [{"id": 901}, {"id": 900}],
                ),
            ),
        ):
            first = strix_pilot.next_queued_job([self.route], 0)
            self.assertEqual(first, (0, 700, 900))
            self.assertEqual(
                strix_pilot.next_queued_job([self.route], 0, exclude={first}),
                (0, 700, 901),
            )

    def test_compact_fallback_skips_an_earlier_standard_job(self):
        jobs = [{"id": 900, "name": "standard"}, {"id": 901, "name": "compact"}]
        with (
            patch.object(strix_pilot, "inventory", return_value=[{"id": 700}]),
            patch.object(strix_pilot, "queued_jobs", return_value=(self.attempt, jobs)),
            patch.object(
                strix_pilot,
                "compact_profile_job",
                side_effect=lambda _repo, job, _blob: job["name"] == "compact",
            ),
        ):
            self.assertEqual(
                strix_pilot.next_queued_job([self.route], 0), (0, 700, 900)
            )
            self.assertEqual(
                strix_pilot.next_queued_job([self.route], 0, compact_only=True),
                (0, 700, 901),
            )

    def test_parallel_light_scan_uses_oldest_candidate_despite_response_order(self):
        route = Route(
            strix_pilot.NEXT, 101, 201, strix_pilot.LIGHT_WORKFLOWS[strix_pilot.NEXT]
        )
        newer_evaluated = Event()

        def jobs(_api, _route, run_id, **kwargs):
            if run_id == 700:
                self.assertTrue(newer_evaluated.wait(2))
            else:
                newer_evaluated.set()
            return self.attempt, [{"id": run_id + 200, "name": "verify"}]

        with (
            patch.object(
                strix_pilot, "inventory", return_value=[{"id": 700}, {"id": 701}]
            ),
            patch.object(strix_pilot, "queued_jobs", side_effect=jobs),
        ):
            self.assertEqual(
                strix_pilot.next_queued_job([route], 0, light_only=True), (0, 700, 900)
            )

    def test_active_single_job_run_does_not_repeat_discovery(self):
        route = Route(
            strix_pilot.NEXT, 101, 201, strix_pilot.LIGHT_WORKFLOWS[strix_pilot.NEXT]
        )
        with (
            patch.object(
                strix_pilot, "inventory", return_value=[{"id": 700}, {"id": 701}]
            ),
            patch.object(
                strix_pilot,
                "queued_jobs",
                return_value=(
                    self.attempt,
                    [{"id": 901, "name": "verify"}],
                ),
            ) as jobs,
        ):
            self.assertEqual(
                strix_pilot.next_queued_job([route], 0, active_single_runs={(0, 700)}),
                (0, 701, 901),
            )
            self.assertEqual([call.args[2] for call in jobs.call_args_list], [701])

    def test_third_worker_only_polls_the_qualified_verify_route(self):
        light = Route(
            strix_pilot.NEXT,
            101,
            201,
            strix_pilot.LIGHT_WORKFLOWS[strix_pilot.NEXT],
        )
        wrong_blob = Route(strix_pilot.NEXT, 101, 201, "d" * 40)
        with (
            patch.object(
                strix_pilot, "inventory", return_value=[{"id": 700}]
            ) as inventory,
            patch.object(
                strix_pilot,
                "queued_jobs",
                return_value=(
                    self.attempt,
                    [
                        {"id": 899, "name": "other"},
                        {"id": 900, "name": "verify"},
                    ],
                ),
            ),
        ):
            self.assertIsNone(
                strix_pilot.next_queued_job(
                    [self.route, wrong_blob], 0, light_only=True
                )
            )
            inventory.assert_not_called()
            self.assertEqual(
                strix_pilot.next_queued_job([self.route, light], 0, light_only=True),
                (1, 700, 900),
            )

    def test_mixed_queue_discovers_slim_jobs_on_approved_alternate_workflows(self):
        blob = "eb5a41165220044dd63431d506e528c564fb6133"
        route = Route(
            "newdarwindev/runspindle",
            101,
            201,
            "d" * 40,
            additional_workflow_blobs=(blob,),
        )
        attempt = Mock(workflow_blob=blob)
        with (
            patch.object(strix_pilot, "mixed_slots_enabled", return_value=True),
            patch.object(strix_pilot, "inventory", return_value=[{"id": 700}]),
            patch.object(
                strix_pilot,
                "queued_jobs",
                return_value=(
                    attempt,
                    [
                        {"id": 899, "name": "validation / rust"},
                        {"id": 900, "name": "validation / component"},
                    ],
                ),
            ) as jobs,
        ):
            self.assertEqual(
                strix_pilot.next_queued_job([self.route, route], 0, light_only=True),
                (1, 700, 900),
            )
            self.assertEqual(jobs.call_args.args[1], route)

    def test_prepared_demo_image_requires_flag_repository_job_and_exact_workflow(self):
        eligible = strix_pilot.prepared_demo_job
        verify = {"name": "verify"}
        demo, workflow = strix_pilot.DEMO, strix_pilot.DEMO_LAYER_WORKFLOW
        self.assertTrue(eligible(True, demo, verify, workflow))
        self.assertFalse(eligible(False, demo, verify, workflow))
        self.assertFalse(eligible(True, strix_pilot.LAB, verify, workflow))
        self.assertFalse(
            eligible(True, demo, {"name": "publish-presentation"}, workflow)
        )
        self.assertFalse(eligible(True, demo, verify, "f" * 40))
        cached_workflow = strix_pilot.DEMO_CHECKOUT_WORKFLOW
        self.assertFalse(eligible(True, demo, verify, cached_workflow))
        self.assertTrue(
            eligible(
                True,
                demo,
                verify | {"head_sha": strix_pilot.DEMO_CHECKOUT_HEAD},
                cached_workflow,
            )
        )
        self.assertTrue(
            eligible(
                True,
                demo,
                verify | {"head_sha": strix_pilot.DEMO_CHECKOUT_MAIN_HEAD},
                cached_workflow,
            )
        )

    def test_tether_node_cache_uses_compact_vm_for_measured_revision(self):
        eligible = strix_pilot.compact_profile_job
        repository = strix_pilot.TETHER
        blob = "ad80e49b7eb14a02eb57bfc1e554b92f58c0203a"
        quality = {
            "head_sha": "cb4d52bf0714cd065b439d515591a2a568b76544",
            "name": "validation / quality",
        }
        self.assertTrue(eligible(repository, quality, blob))
        self.assertTrue(
            eligible(repository, quality | {"name": "validation / component"}, blob)
        )
        self.assertFalse(eligible(repository, quality | {"head_sha": "a" * 40}, blob))
        self.assertFalse(eligible(repository, quality, "b" * 40))

    def test_measured_tether_alternate_aggregate_uses_light_slot(self):
        primary = strix_pilot.LIGHT_AGGREGATE_WORKFLOWS[strix_pilot.TETHER]
        alternate = "d86b2440139eea7bc522eb4dfc3920cd759bec7e"
        route = Route(
            strix_pilot.TETHER,
            100,
            200,
            primary,
            additional_workflow_blobs=(alternate,),
        )
        job = {
            "head_sha": "60e758b5b8ac682d7fb2c0763aac889cd8080edd",
            "name": "validation / strix-linux-x64",
        }
        self.assertTrue(strix_pilot.light_profile_job(route, job, alternate))
        self.assertFalse(
            strix_pilot.light_profile_job(
                route, job | {"head_sha": "a" * 40}, alternate
            )
        )
        self.assertFalse(
            strix_pilot.light_profile_job(
                route, job | {"name": "validation / component"}, alternate
            )
        )
        node_blob = "ad80e49b7eb14a02eb57bfc1e554b92f58c0203a"
        node_route = Route(
            strix_pilot.TETHER,
            100,
            200,
            primary,
            additional_workflow_blobs=(node_blob,),
        )
        node_job = job | {"head_sha": "cb4d52bf0714cd065b439d515591a2a568b76544"}
        self.assertTrue(strix_pilot.light_profile_job(node_route, node_job, node_blob))
        self.assertFalse(strix_pilot.light_profile_job(node_route, job, node_blob))

    def test_measured_runspindle_revision_routes_only_approved_jobs_to_slot_three(self):
        repository = "newdarwindev/runspindle"
        blob = strix_pilot.LIGHT_AGGREGATE_WORKFLOWS[repository]
        route = Route(repository, 100, 200, blob)
        head = "1880adfa713a6eeacbc4887722a5f11d9bea263b"
        mutation = {"head_sha": head, "name": "validation / mutation_3"}
        component = mutation | {"name": "validation / component"}
        self.assertTrue(strix_pilot.light_profile_job(route, mutation, blob))
        self.assertFalse(
            strix_pilot.light_profile_job(
                route, mutation | {"head_sha": "a" * 40}, blob
            )
        )
        self.assertFalse(strix_pilot.light_profile_job(route, mutation, "b" * 40))
        self.assertFalse(strix_pilot.light_profile_job(route, component, blob))
        self.assertTrue(strix_pilot.compact_profile_job(repository, component, blob))
        measured = component | {"head_sha": "93009f2709518a893a3894e908441fc84fab6a9f"}
        self.assertTrue(strix_pilot.compact_profile_job(repository, measured, blob))
        self.assertTrue(
            strix_pilot.compact_profile_job(
                repository, measured | {"name": "validation / rust"}, blob
            )
        )
        self.assertFalse(
            strix_pilot.compact_profile_job(
                repository, measured | {"name": "validation / mutation_3"}, blob
            )
        )

    def test_compact_profile_accepts_only_qualified_workflows_and_jobs(self):
        verify = {"name": "validation / quality"}
        blob = "ef7080f2f8d334f5e9353e06fe187afd8e1065b1"
        eligible = strix_pilot.compact_profile_job
        self.assertTrue(eligible(strix_pilot.BROWSER, verify, blob))
        self.assertFalse(eligible(strix_pilot.BROWSER, verify, "a" * 40))
        self.assertFalse(
            eligible(strix_pilot.BROWSER, {"name": "validation / rust"}, blob)
        )
        self.assertFalse(eligible(strix_pilot.DEMO, verify, blob))
        component = {"name": "validation / component"}
        self.assertFalse(eligible(strix_pilot.BROWSER, component, blob))
        self.assertTrue(
            eligible(
                strix_pilot.BROWSER,
                component
                | {
                    "head_sha": "e47fb7b7ab7e2efe9bc563fd127467bc588d8acc",
                },
                blob,
            )
        )

    def test_compact_profile_accepts_measured_host_and_browser_jobs(self):
        eligible = strix_pilot.compact_profile_job
        host_blob = "1224fd80383058a9c4eafad9bfdab8410cd56933"
        host = {
            "name": "validation / mutation_3",
            "head_sha": "559270de822e89e5ee7306e222a9aa9a317086c4",
        }
        self.assertTrue(eligible(strix_pilot.HOST, host, host_blob))
        rust = host | {"name": "validation / rust"}
        self.assertTrue(eligible(strix_pilot.HOST, rust, host_blob))
        self.assertFalse(
            eligible(strix_pilot.HOST, rust | {"head_sha": "a" * 40}, host_blob)
        )
        self.assertFalse(eligible(strix_pilot.HOST, rust, "b" * 40))
        self.assertFalse(
            eligible(
                strix_pilot.HOST, host | {"name": "validation / mutation_1"}, host_blob
            )
        )
        browser = {
            "name": "validation / component",
            "head_sha": "122a02fa948eed8c98332c38eb62ffc021afeeca",
        }
        self.assertTrue(
            eligible(
                strix_pilot.BROWSER,
                browser,
                "ef7080f2f8d334f5e9353e06fe187afd8e1065b1",
            )
        )

    def test_console_compact_trial_requires_the_baselined_revision(self):
        eligible = strix_pilot.compact_profile_job
        blob = "dcd890f5ade00e4c9a77cf511d6cedac38303597"
        job = {
            "name": "validation / quality",
            "head_sha": "ca89e2b3c1394c3d2c0941a5d27ec1f64c4876ce",
        }
        self.assertTrue(eligible(strix_pilot.CONSOLE, job, blob))
        measured_component = {
            "name": "validation / component",
            "head_sha": "d076276e632b0d76aedb21717bc4d02899a410f4",
        }
        self.assertTrue(eligible(strix_pilot.CONSOLE, measured_component, blob))
        self.assertTrue(
            eligible(
                strix_pilot.CONSOLE,
                measured_component
                | {
                    "head_sha": "487a16b2e1bf4d5305bcee551a0aec995d1b3159",
                },
                blob,
            )
        )
        self.assertTrue(
            eligible(
                strix_pilot.CONSOLE,
                job | {"name": "validation / mutation_1"},
                blob,
            )
        )
        self.assertFalse(
            eligible(
                strix_pilot.CONSOLE,
                job | {"name": "validation / mutation_2"},
                blob,
            )
        )
        self.assertFalse(
            eligible(strix_pilot.CONSOLE, job | {"head_sha": "a" * 40}, blob)
        )
        self.assertFalse(eligible(strix_pilot.CONSOLE, job, "a" * 40))

    def test_effective_memory_limit_follows_the_reviewed_host_profile(self):
        with patch.object(strix_pilot, "light_slot_enabled", return_value=False):
            for slot in (0, 1):
                self.assertEqual(strix_pilot.slot_memory_limit(slot), 7 * 1024**3)
                with patch.object(Path, "read_text", return_value=str(7 * 1024**3)):
                    strix_pilot.parallel_memory_group(slot)
                with patch.object(Path, "read_text", return_value=str(6656 * 1024**2)):
                    with self.assertRaises(strix_pilot.CapacityUnavailable):
                        strix_pilot.parallel_memory_group(slot)
        with patch.object(strix_pilot, "light_slot_enabled", return_value=True):
            self.assertEqual(strix_pilot.slot_memory_limit(0), 6656 * 1024**2)
            self.assertEqual(strix_pilot.slot_memory_limit(1), 6656 * 1024**2)
            self.assertEqual(strix_pilot.slot_memory_limit(2), 2560 * 1024**2)

    def test_compact_profile_requires_the_effective_cgroup_limit(self):
        compact = strix_pilot.COMPACT_MEMORY_LIMIT
        with patch.object(Path, "read_text", return_value=str(compact)):
            self.assertEqual(
                strix_pilot.parallel_memory_group(0, compact).name,
                "runspindle-vm-0.service",
            )
            with self.assertRaises(strix_pilot.CapacityUnavailable):
                strix_pilot.parallel_memory_group(0)
            with self.assertRaises(strix_pilot.CapacityUnavailable):
                strix_pilot.parallel_memory_group(2, compact)

    def test_cleanup_can_defer_only_a_verified_remote_runner(self):
        state = Mock()
        state.active.return_value = [{"repository": "runspindle-core"}]
        with patch.object(
            strix_pilot,
            "reconcile_stopped_resource",
            side_effect=strix_pilot.RunnerCleanupPending("runner still busy"),
        ):
            self.assertEqual(
                strix_pilot.reconcile_stopped_direct(
                    state, Mock(), Mock(), allow_pending=True
                ),
                {"newdarwindev/runspindle-core"},
            )
            with self.assertRaises(strix_pilot.RunnerCleanupPending):
                strix_pilot.reconcile_stopped_direct(state, Mock(), Mock())
        with patch.object(
            strix_pilot,
            "reconcile_stopped_resource",
            side_effect=RuntimeError("VM remains"),
        ):
            with self.assertRaisesRegex(RuntimeError, "VM remains"):
                strix_pilot.reconcile_stopped_direct(
                    state, Mock(), Mock(), allow_pending=True
                )

    def test_uncertain_resource_requires_a_stopped_vm_and_originals(self):
        resource = {
            "id": "core-guest",
            "slot": 1,
            "repository": "runspindle-core",
            "phase": "uncertain",
            "runner_name": "runspindle-fleet-core-guest",
            "details": {
                "isolated_direct_pilot": True,
                "image_sha256": strix_pilot.IMAGE_SHA,
            },
        }
        guest = {"resource_id": "core-guest", "ActiveState": "inactive", "MainPID": 0}
        with self.assertRaisesRegex(RuntimeError, "occupied or unresolved"):
            strix_pilot.verified_stopped_resource(
                Mock(), Mock(), Mock(return_value=guest), resource
            )
        resource["details"]["original_retention_complete"] = True
        guest["ActiveState"] = "active"
        with self.assertRaisesRegex(RuntimeError, "occupied or unresolved"):
            strix_pilot.verified_stopped_resource(
                Mock(), Mock(), Mock(return_value=guest), resource
            )

    def test_stopped_peer_must_match_ownership_and_have_no_remaining_cgroup(self):
        peer = {"id": "current", "slot": 2}
        stopped = {"resource_id": "current", "ActiveState": "inactive", "MainPID": "0"}
        with patch.object(Path, "exists", return_value=False):
            self.assertTrue(strix_pilot.peer_has_stopped(peer, stopped))
            self.assertFalse(
                strix_pilot.peer_has_stopped(
                    peer,
                    stopped | {"resource_id": "different"},
                )
            )
            self.assertFalse(
                strix_pilot.peer_has_stopped(peer, stopped | {"MainPID": "123"})
            )
        with patch.object(Path, "exists", return_value=True):
            self.assertFalse(strix_pilot.peer_has_stopped(peer, stopped))

    def test_isolated_peer_allows_other_repository_preparation_only(self):
        peer = {
            "details": {"direct_batch": "current"},
            "phase": "isolated",
            "repository": "core",
        }
        ready = strix_pilot.peer_ready_for_admission
        self.assertTrue(ready(peer, "current", "host", True))
        self.assertFalse(ready(peer, "current", "core", True))
        self.assertFalse(ready(peer, "earlier", "host", True))
        self.assertFalse(ready(peer, "current", "host", False))
        self.assertFalse(ready(peer | {"phase": "starting"}, "current", "host", True))
        self.assertTrue(ready(peer | {"phase": "registered"}, "current", "core", True))

    def test_mixed_profile_bounds_sum_and_places_the_fourth_guest_by_budget(self):
        def occupant(slot, limit):
            return {"slot": slot, "details": {"memory_limit_bytes": limit}}

        ordinary, light = (
            strix_pilot.STANDARD_GUEST_MEMORY_LIMIT,
            strix_pilot.MIXED_MEMORY_LIMIT,
        )
        medium = strix_pilot.MIXED_MEDIUM_LIMIT
        slim = strix_pilot.MIXED_SLIM_LIMIT
        heavy = [occupant(0, ordinary), occupant(1, ordinary)]
        self.assertEqual(strix_pilot.mixed_slot(heavy, ordinary), 2)
        self.assertEqual(strix_pilot.mixed_slot(heavy, light), 3)
        self.assertEqual(strix_pilot.mixed_slot(heavy + [occupant(3, light)], light), 2)
        self.assertEqual(strix_pilot.mixed_slot(heavy + [occupant(3, light)], slim), 2)
        self.assertEqual(
            strix_pilot.mixed_slot([occupant(n, slim) for n in (3, 2, 0)], slim), 1
        )
        self.assertIsNone(strix_pilot.mixed_slot(heavy + [occupant(3, light)], medium))
        self.assertIsNone(
            strix_pilot.mixed_slot(heavy + [occupant(2, ordinary)], light)
        )
        self.assertEqual(
            strix_pilot.mixed_slot([occupant(3, light), occupant(2, light)], light), 0
        )
        self.assertIsNone(
            strix_pilot.mixed_slot([occupant(n, light) for n in (0, 1, 2)], medium)
        )
        self.assertEqual(
            strix_pilot.mixed_slot([occupant(n, slim) for n in (3, 2, 0)], light), 1
        )

    def test_historical_budgets_are_pinned_by_repository_workflow_and_partition(self):
        def budget(repo, partition, digest=None):
            digest = digest or next(
                blob for name, blob in strix_pilot.MIXED_JOB_PROFILES if name == repo
            )
            route = Route("newdarwindev/" + repo, 101, 201, digest)
            return strix_pilot.mixed_job_memory(
                route, {"name": "validation / " + partition}, digest
            )

        ordinary, light = (
            strix_pilot.STANDARD_GUEST_MEMORY_LIMIT,
            strix_pilot.MIXED_MEMORY_LIMIT,
        )
        medium = strix_pilot.MIXED_MEDIUM_LIMIT
        self.assertEqual(
            budget("runspindle", "mutation_4"), strix_pilot.MIXED_SLIM_LIMIT
        )
        self.assertEqual(budget("runspindle", "rust"), light)
        self.assertEqual(
            budget("runspindle", "component"), strix_pilot.MIXED_SLIM_LIMIT
        )
        self.assertEqual(
            budget("runspindle-browser", "rust"), strix_pilot.MIXED_SLIM_LIMIT
        )
        platform_blob = "1224fd80383058a9c4eafad9bfdab8410cd56933"
        self.assertEqual(budget("runspindle-host", "rust", platform_blob), medium)
        self.assertEqual(
            budget(
                "runspindle-host", "rust", "8172c1ec7f9c028c8f1281d7756541a17982f911"
            ),
            ordinary,
        )
        self.assertEqual(budget("runspindle-platform", "component"), medium)
        self.assertEqual(
            budget("runspindle-platform", "rust"), strix_pilot.MIXED_SLIM_LIMIT
        )
        packed_platform = "8172c1ec7f9c028c8f1281d7756541a17982f911"
        for partition in (
            "quality",
            "mutation_1",
            "mutation_2",
            "mutation_4",
            "strix-linux-x64",
        ):
            self.assertEqual(
                budget("runspindle-platform", partition, packed_platform),
                strix_pilot.MIXED_SLIM_LIMIT,
            )
        self.assertEqual(
            budget("runspindle-platform", "component", packed_platform), medium
        )
        self.assertEqual(
            budget("runspindle-platform", "rust", packed_platform), ordinary
        )
        self.assertEqual(
            budget("runspindle-platform", "mutation_3", packed_platform), ordinary
        )
        self.assertEqual(
            budget("runspindle-core", "component"), strix_pilot.MIXED_SLIM_LIMIT
        )
        self.assertEqual(budget("runspindle-core", "rust"), ordinary)
        self.assertEqual(budget("runspindle-core", "auth_1"), ordinary)
        self.assertEqual(budget("runspindle-core", "mutation_1"), ordinary)
        self.assertEqual(budget("runspindle-core", "quality", "b" * 40), ordinary)

    def test_watched_workflow_profiles_use_measured_limits(self):
        def budget(repo, blob, partition):
            route = Route("newdarwindev/" + repo, 101, 201, blob)
            job = {"name": "validation / " + partition}
            return strix_pilot.mixed_job_memory(route, job, blob)

        root = "c98c66b84136c2d270406eb9a7ee3efc9bfb3725"
        self.assertEqual(
            budget("runspindle", root, "mutation_1"), strix_pilot.MIXED_SLIM_LIMIT
        )
        self.assertEqual(
            budget("runspindle", root, "rust"), strix_pilot.MIXED_MEMORY_LIMIT
        )
        self.assertEqual(
            budget("runspindle", root, "mutation_2"),
            strix_pilot.STANDARD_GUEST_MEMORY_LIMIT,
        )
        original_root = "bba7664a55dc961f339579c84bdcbde86af720c9"
        self.assertEqual(
            budget("runspindle", original_root, "mutation_4"),
            strix_pilot.MIXED_SLIM_LIMIT,
        )

        host = "244fc947a89a5fe03e04bc1a761842647da24148"
        self.assertEqual(
            budget("runspindle-host", host, "mutation_1"),
            strix_pilot.MIXED_MEDIUM_LIMIT,
        )
        self.assertEqual(
            budget("runspindle-host", host, "mutation_3"),
            strix_pilot.MIXED_MEDIUM_LIMIT,
        )
        self.assertEqual(
            budget("runspindle-host", host, "quality"),
            strix_pilot.MIXED_SLIM_LIMIT,
        )
        self.assertEqual(
            budget("runspindle-host", host, "mutation_2"),
            strix_pilot.STANDARD_GUEST_MEMORY_LIMIT,
        )
        original_host = "1224fd80383058a9c4eafad9bfdab8410cd56933"
        self.assertEqual(
            budget("runspindle-host", original_host, "mutation_2"),
            strix_pilot.MIXED_MEDIUM_LIMIT,
        )

        core = "744358f5cf2653f7bb39d38323b9331271967e7d"
        self.assertEqual(
            budget("runspindle-core", core, "component"),
            strix_pilot.MIXED_SLIM_LIMIT,
        )
        self.assertEqual(
            budget("runspindle-core", core, "auth_1"),
            strix_pilot.STANDARD_GUEST_MEMORY_LIMIT,
        )

    def test_boot_overlap_requires_verified_start_in_the_same_batch(self):
        details = {"direct_batch": "batch"}
        peer = {"details": details, "phase": "starting", "repository": "runspindle"}
        ready = strix_pilot.peer_ready_for_admission
        self.assertFalse(
            ready(peer, "batch", "runspindle-core", True, overlap_boot=True)
        )
        details["boot_admitted"] = True
        self.assertTrue(
            ready(peer, "batch", "runspindle-core", True, overlap_boot=True)
        )
        self.assertTrue(ready(peer, "batch", "runspindle", True, overlap_boot=True))
        self.assertFalse(
            ready(peer, "other", "runspindle-core", True, overlap_boot=True)
        )
        self.assertFalse(ready(peer, "batch", "runspindle-core", True))

    def test_slim_fill_requires_four_slim_budgets_but_not_full_mixed_budget(self):
        floor = (
            strix_pilot.THREE_ORDINARY_HOST_MEMORY_RESERVE
            + 4 * strix_pilot.MIXED_SLIM_LIMIT
        )
        ceiling = (
            strix_pilot.THREE_ORDINARY_HOST_MEMORY_RESERVE
            + 3 * strix_pilot.MIXED_SLIM_LIMIT
            + strix_pilot.STANDARD_GUEST_MEMORY_LIMIT
        )
        self.assertFalse(strix_pilot.slim_fill_has_headroom(floor - 1))
        self.assertTrue(strix_pilot.slim_fill_has_headroom(floor))
        self.assertTrue(strix_pilot.slim_fill_has_headroom(ceiling - 1))
        self.assertFalse(strix_pilot.slim_fill_has_headroom(ceiling))

    def test_mixed_scheduler_fills_four_and_checks_light_jobs_for_the_last_slot(self):
        self.assert_mixed_fill(slim_fill=False)

    def test_pressure_window_prefers_slim_through_four_admissions(self):
        self.assert_mixed_fill(slim_fill=True)

    def test_fourth_slot_falls_back_to_another_measured_profile(self):
        self.assert_mixed_fill(slim_fill=True, fourth_is_slim=False)

    def assert_mixed_fill(self, *, slim_fill, fourth_is_slim=True):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            candidates = [(0, 700 + index, 900 + index) for index in range(4)]

            def queued(routes, cursor, exclude, *, light_only=False):
                job = next((job for job in candidates if job not in exclude), None)
                if job is not None:
                    if job == candidates[-1] and not fourth_is_slim:
                        return None if light_only else job
                    self.assertEqual(light_only, slim_fill or job == candidates[-1])
                return job

            def worker(args):
                (root / str(args.job_id)).touch()
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    if all((root / str(job[-1])).exists() for job in candidates):
                        return 0
                    time.sleep(0.02)
                return 2

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "mixed_slots_enabled", return_value=True),
                patch.object(strix_pilot, "light_slot_enabled", return_value=False),
                patch.object(strix_pilot, "run", side_effect=worker),
                patch.object(strix_pilot, "next_queued_job", side_effect=queued),
            ):
                statuses, _ = strix_pilot.run_parallel(
                    root / "routes.json",
                    [self.route],
                    candidates[0],
                    Event(),
                    slim_fill=slim_fill,
                )
            self.assertEqual(statuses, {0})

    def test_lab_light_profile_requires_its_qualified_workflow(self):
        workflow = "fb048fa31ecec128f2518f847eb67d04307e3705"
        self.assertTrue(
            strix_pilot.light_workflow(Route(strix_pilot.LAB, 101, 201, workflow))
        )
        self.assertFalse(
            strix_pilot.light_workflow(Route(strix_pilot.LAB, 101, 201, "f" * 40))
        )
        self.assertFalse(
            strix_pilot.light_workflow(Route(strix_pilot.NEXT, 101, 201, workflow))
        )

    def test_third_light_worker_can_start_while_two_general_workers_are_live(self):
        self.assert_third_worker_runs(light=True)

    def test_third_ordinary_worker_can_start_while_two_general_workers_are_live(self):
        self.assert_third_worker_runs(light=False)

    def assert_third_worker_runs(self, *, light):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            routes = [
                self.route,
                Route(
                    strix_pilot.NEXT,
                    101,
                    201,
                    strix_pilot.LIGHT_WORKFLOWS[strix_pilot.NEXT],
                ),
            ]
            first, second, third = (
                (0, 700, 900),
                (0, 700, 901),
                (1 if light else 0, 701, 902),
            )

            def queued(
                approved, cursor, exclude, *, light_only=False, active_single_runs=()
            ):
                if second not in exclude:
                    self.assertFalse(light_only)
                    return second
                if third not in exclude:
                    self.assertEqual(light_only, light)
                    return third
                return None

            def worker(args):
                (root / str(args.job_id)).touch()
                deadline = time.monotonic() + 6
                while not all(
                    (root / str(job[2])).exists() for job in (first, second, third)
                ):
                    if time.monotonic() >= deadline:
                        return 2
                    time.sleep(0.02)
                return 0

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "light_slot_enabled", return_value=light),
                patch.object(
                    strix_pilot, "third_ordinary_slot_enabled", return_value=not light
                ),
                patch.object(strix_pilot, "run", side_effect=worker),
                patch.object(strix_pilot, "next_queued_job", side_effect=queued),
            ):
                statuses, _ = strix_pilot.run_parallel(
                    root / "routes.json",
                    routes,
                    first,
                    Event(),
                )
            self.assertEqual(statuses, {0})

    def test_deferred_general_job_rechecks_light_queue_without_waiting(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            light = Route(LAB, 101, 201, strix_pilot.LIGHT_WORKFLOWS[LAB])
            first, general, verify = (0, 700, 900), (0, 701, 901), (1, 702, 902)
            scans = []

            def queued(
                routes, cursor, exclude, *, light_only=False, active_single_runs=()
            ):
                scans.append(light_only)
                if len(scans) == 1:
                    return general
                if len(scans) == 2:
                    return None
                return verify if verify not in exclude else None

            def worker(args):
                if args.job_id == general[2]:
                    time.sleep(2.5)
                    raise strix_pilot.CapacityUnavailable("test headroom")
                marker = root / "light-started"
                if args.job_id == verify[2]:
                    marker.touch()
                    return 0
                deadline = time.monotonic() + 8
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                return 0 if marker.exists() else 2

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "light_slot_enabled", return_value=True),
                patch.object(strix_pilot, "run", side_effect=worker),
                patch.object(strix_pilot, "next_queued_job", side_effect=queued),
            ):
                statuses, _ = strix_pilot.run_parallel(
                    root / "routes.json",
                    [self.route, light],
                    first,
                    Event(),
                )
            self.assertEqual(scans[:3], [False, True, True])
            self.assertEqual(statuses, {0, strix_pilot.CAPACITY_DEFERRED})

    def test_failed_job_frees_slot_without_waiting_for_next_poll(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first, second, replacement = [(0, 700, job) for job in (900, 901, 902)]
            peer_running = root / "peer-running"
            replacement_running = root / "replacement-running"

            def worker(args):
                if args.job_id == replacement[2]:
                    replacement_running.touch()
                    return 0
                if args.job_id == second[2]:
                    peer_running.touch()
                    marker = replacement_running
                    status = 0
                else:
                    marker = peer_running
                    status = 1
                deadline = time.monotonic() + 7
                while not marker.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                return status if marker.exists() else 2

            def queued(routes, cursor, exclude):
                return next(
                    (job for job in (second, replacement) if job not in exclude), None
                )

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "light_slot_enabled", return_value=False),
                patch.object(strix_pilot, "run", side_effect=worker),
                patch.object(strix_pilot, "next_queued_job", side_effect=queued),
            ):
                statuses, _ = strix_pilot.run_parallel(
                    root / "routes.json",
                    [self.route],
                    first,
                    Event(),
                )
            self.assertEqual(statuses, {0, 1})

    def admission(
        self,
        occupied,
        fleet,
        pool,
        *,
        root=31 * 1024**3,
        memory=14 * 1024**3,
        metadata=4,
        mode="rw",
        extra=0,
        **options,
    ):
        chunk = 64 * 1024
        total = 120 * 1024**3 // chunk
        sectors = total * (chunk // 512)
        used = total - pool // chunk
        table = f"0 {sectors} thin-pool 253:0 253:1 {chunk // 512} 0"
        status = f"0 {sectors} thin-pool 1 {metadata}/100 {used}/{total} - {mode}"
        storage = Mock(return_value={"fleet": fleet, "state": fleet})
        with (
            patch.object(
                strix_pilot.subprocess, "check_output", side_effect=[table, status]
            ),
            patch.object(
                Path, "read_text", return_value=f"MemAvailable: {memory // 1024} kB"
            ),
            patch.object(
                strix_pilot.shutil, "disk_usage", return_value=Mock(free=root)
            ),
        ):
            return strix_pilot.admission_budget(
                Path("/synthetic"), occupied, extra, storage, **options
            )

    def test_mixed_first_guest_uses_its_own_cap_and_host_reserve(self):
        gib = strix_pilot.GIB
        required = (
            strix_pilot.MIXED_SLIM_LIMIT
            + strix_pilot.THREE_ORDINARY_HOST_MEMORY_RESERVE
        )
        self.admission(
            set(), 60 * gib, 60 * gib, memory=required, minimum_memory=required
        )
        with self.assertRaises(strix_pilot.InsufficientMemory):
            self.admission(
                set(),
                60 * gib,
                60 * gib,
                memory=required - 1024,
                minimum_memory=required,
            )

    def test_ordinary_first_guest_uses_its_own_cap_and_host_reserve(self):
        gib = strix_pilot.GIB
        required = (
            strix_pilot.STANDARD_GUEST_MEMORY_LIMIT
            + strix_pilot.PARALLEL_HOST_MEMORY_RESERVE
        )
        self.assertLess(required, strix_pilot.SINGLE_MEMORY_RESERVE)
        self.admission(
            set(), 60 * gib, 60 * gib, memory=required, minimum_memory=required
        )
        with self.assertRaises(strix_pilot.InsufficientMemory):
            self.admission(
                set(),
                60 * gib,
                60 * gib,
                memory=required - 1024,
                minimum_memory=required,
            )

    def test_admission_checks_both_storage_legs_at_each_occupancy(self):
        gib = 1024**3
        for occupied, required in (
            (set(), strix_pilot.SINGLE_DISK_RESERVE),
            ({0}, strix_pilot.PARALLEL_DISK_RESERVE),
            ({2}, strix_pilot.PARALLEL_DISK_RESERVE),
            ({0, 2}, strix_pilot.THREE_SLOT_DISK_RESERVE),
        ):
            with self.subTest(occupied=occupied):
                budget, reserve = self.admission(occupied, required, required)
                self.assertEqual(reserve, required)
                self.assertEqual(budget["pool_free"], required)
                with self.assertRaises(strix_pilot.CapacityUnavailable):
                    self.admission(occupied, required - 1, 100 * gib)
                with self.assertRaises(strix_pilot.CapacityUnavailable):
                    self.admission(occupied, 100 * gib, required - 64 * 1024)
        self.admission(set(), 74 * gib, 75 * gib)
        self.admission({0}, 74 * gib, 75 * gib)
        with self.assertRaises(strix_pilot.CapacityUnavailable):
            self.admission({0}, 71 * gib, 75 * gib)

    def test_admission_preserves_root_ram_metadata_and_large_peer_reserves(self):
        gib = 1024**3
        self.assertEqual(strix_pilot.SINGLE_DISK_RESERVE, 46 * gib + 3 * gib // 4)
        self.assertEqual(strix_pilot.PARALLEL_DISK_RESERVE, 71 * gib + 3 * gib // 4)
        for readings in (
            {"root": 30 * gib - 1},
            {"memory": 13 * gib - 1024},
            {"metadata": 80},
            {"mode": "ro"},
        ):
            with self.subTest(readings=readings):
                with self.assertRaises(strix_pilot.CapacityUnavailable):
                    self.admission(set(), 100 * gib, 100 * gib, **readings)
        self.admission(set(), 47 * gib, 47 * gib, root=30 * gib, memory=13 * gib)
        for occupied, extra, boundary in (
            (set(), 2, strix_pilot.SINGLE_DISK_RESERVE + 2 * gib),
            ({0}, 2, strix_pilot.PARALLEL_DISK_RESERVE + 2 * gib),
            ({0}, 4, strix_pilot.PARALLEL_DISK_RESERVE + 4 * gib),
        ):
            with self.subTest(occupied=occupied, extra=extra):
                with self.assertRaises(strix_pilot.CapacityUnavailable):
                    self.admission(occupied, boundary - 1, 100 * gib, extra=extra * gib)
                self.admission(occupied, boundary, boundary, extra=extra * gib)

    def test_missing_capacity_measurements_defer_at_either_occupancy(self):
        directory = Path("/synthetic/state")
        for occupied in (set(), {0}):
            with self.subTest(occupied=occupied):
                for storage in (
                    Mock(side_effect=OSError("mount unavailable")),
                    Mock(return_value={"state": 90 * 1024**3}),
                ):
                    with patch.object(
                        strix_pilot.subprocess, "check_output", return_value="invalid"
                    ):
                        with self.assertRaises(strix_pilot.CapacityUnavailable):
                            strix_pilot.admission_budget(
                                directory, occupied, 0, storage
                            )

    def test_light_slot_uses_two_guest_reserve_until_admitting_a_third(self):
        reserve = strix_pilot.reserve_guest_disk
        two = strix_pilot.PARALLEL_DISK_RESERVE
        three = strix_pilot.THREE_SLOT_DISK_RESERVE
        self.assertEqual(reserve({2}, two, 0), two)
        self.assertEqual(reserve({0}, three - 1, 0), two)
        self.assertEqual(reserve({0, 1}, three, 0), three)
        with self.assertRaises(strix_pilot.CapacityUnavailable):
            reserve({0, 2}, three - 1, 0)
        with self.assertRaises(strix_pilot.CapacityUnavailable):
            reserve({2}, two, strix_pilot.CORE_SEED_DISK_EXTRA)

    def test_third_slot_tries_alternative_after_ram_deferral(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first, second, deferred, alternative = [
                (0, 700, number) for number in range(900, 904)
            ]
            alternative_started = root / "alternative-started"

            def worker(args):
                if args.job_id == deferred[2]:
                    raise strix_pilot.InsufficientMemory("test headroom")
                if args.job_id == alternative[2]:
                    alternative_started.touch()
                    return 0
                deadline = time.monotonic() + 8
                while not alternative_started.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                return 0 if alternative_started.exists() else 2

            def queued(routes, cursor, exclude, **options):
                return next(
                    (
                        job
                        for job in (second, deferred, alternative)
                        if job not in exclude
                    ),
                    None,
                )

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "light_slot_enabled", return_value=True),
                patch.object(strix_pilot, "light_slot_reserved", return_value=False),
                patch.object(strix_pilot, "run", side_effect=worker),
                patch.object(strix_pilot, "next_queued_job", side_effect=queued),
            ):
                statuses, _ = strix_pilot.run_parallel(
                    root / "routes.json",
                    [self.route],
                    first,
                    Event(),
                )
            self.assertTrue(alternative_started.exists())
            self.assertEqual(statuses, {0, strix_pilot.CAPACITY_DEFERRED})

    def test_light_peer_gets_one_compact_alternative_after_ram_deferral(self):
        light = Route(
            strix_pilot.NEXT, 101, 201, strix_pilot.LIGHT_WORKFLOWS[strix_pilot.NEXT]
        )
        first, deferred, compact = (0, 700, 900), (1, 701, 901), (1, 701, 902)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            compact_started = root / "compact-started"

            def worker(args):
                if args.job_id == deferred[2]:
                    raise strix_pilot.InsufficientMemory("test headroom")
                if args.job_id == compact[2]:
                    compact_started.touch()
                    return 0
                deadline = time.monotonic() + 8
                while not compact_started.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                return 0 if compact_started.exists() else 2

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "light_slot_enabled", return_value=True),
                patch.object(
                    strix_pilot,
                    "enabled_flag",
                    side_effect=lambda path: path == strix_pilot.COMPACT_PROFILE_FLAG,
                ),
                patch.object(strix_pilot, "run", side_effect=worker),
                patch.object(
                    strix_pilot,
                    "next_queued_job",
                    side_effect=[deferred, compact, None],
                ) as queue,
            ):
                statuses, _ = strix_pilot.run_parallel(
                    root / "routes.json",
                    [light, self.route],
                    first,
                    Event(),
                )

        self.assertEqual(statuses, {0, strix_pilot.CAPACITY_DEFERRED})
        self.assertTrue(queue.call_args_list[1].kwargs["compact_only"])
        self.assertIn(deferred, queue.call_args_list[1].kwargs["exclude"])

    def test_capacity_deferred_job_is_retried_while_peer_remains_live(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = (0, 700, 900), (0, 700, 901)

            def job(args):
                deferred = root / "deferred"
                finished = root / "finished"
                if args.job_id == second[2]:
                    if not deferred.exists():
                        deferred.touch()
                        raise strix_pilot.CapacityUnavailable("test headroom")
                    finished.touch()
                    return 0
                deadline = time.monotonic() + 7
                while not finished.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                return 0 if finished.exists() else 2

            def queued(routes, cursor, exclude):
                return second if second not in exclude else None

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "light_slot_enabled", return_value=False),
                patch.object(strix_pilot, "VACANT_SLOT_POLL_SECONDS", 0),
                patch.object(strix_pilot, "run", side_effect=job),
                patch.object(strix_pilot, "next_queued_job", side_effect=queued),
            ):
                statuses, _ = strix_pilot.run_parallel(
                    root / "routes.json",
                    [self.route],
                    first,
                    Event(),
                )
            self.assertEqual(statuses, {0, strix_pilot.CAPACITY_DEFERRED})

    def test_small_ram_shortfall_gets_early_retry_while_peer_remains_live(self):
        self.assert_early_parallel_retry(
            strix_pilot.NearMemoryLimit, "CAPACITY_RECHECK_SECONDS"
        )

    def test_starting_peer_gets_early_retry_while_peer_remains_live(self):
        self.assert_early_parallel_retry(
            strix_pilot.PeerStarting, "PEER_STARTING_RECHECK_SECONDS"
        )

    def assert_early_parallel_retry(self, temporary_error, retry_interval):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = (0, 700, 900), (0, 700, 901)

            def job(args):
                deferred = root / "deferred"
                finished = root / "finished"
                if args.job_id == second[2]:
                    if not deferred.exists():
                        deferred.touch()
                        raise temporary_error("test temporary admission deferral")
                    finished.touch()
                    return 0
                deadline = time.monotonic() + 7
                while not finished.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                return 0 if finished.exists() else 2

            def queued(routes, cursor, exclude):
                return second if second not in exclude else None

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "light_slot_enabled", return_value=False),
                patch.object(strix_pilot, retry_interval, 0),
                patch.object(strix_pilot, "run", side_effect=job),
                patch.object(strix_pilot, "next_queued_job", side_effect=queued),
            ):
                statuses, _ = strix_pilot.run_parallel(
                    root / "routes.json",
                    [self.route],
                    first,
                    Event(),
                )
            self.assertEqual(statuses, {0, strix_pilot.CAPACITY_DEFERRED})

    def test_stopped_payload_is_discarded_and_serial_log_survives_retry(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            slot = root / "slot"
            slot.mkdir()
            (slot / "disk.qcow2").write_bytes(b"overlay")
            (slot / "seed.iso").write_bytes(b"seed")
            (slot / "serial.log").write_bytes(b"entire serial log")
            state = Mock()
            backend = Mock(ROOT=root)
            backend.digest.side_effect = lambda file: hashlib.sha256(
                file.read_bytes()
            ).hexdigest()
            resource = {"id": "example"}
            archive_root = root / "retained/example"
            archive_root.mkdir(parents=True, mode=0o700)
            archive_root.chmod(0o700)
            strix_pilot.dispose_stopped_payload(state, resource, slot, backend)

            archive = root / "retained/example"
            self.assertEqual(list(slot.iterdir()), [])
            self.assertEqual(
                [entry.name for entry in archive.iterdir()], ["serial.log"]
            )
            self.assertEqual(
                (archive / "serial.log").read_bytes(), b"entire serial log"
            )
            intent = state.update.call_args_list[0].kwargs["guest_payload_disposal"]
            resource["details"] = {"guest_payload_disposal": intent}
            strix_pilot.dispose_stopped_payload(state, resource, slot, backend)
            self.assertEqual(
                state.update.call_args.kwargs,
                {
                    "guest_payload_disposal_complete": True,
                    "retention_custody_verified": True,
                    "image_retained_dependencies_v1": [],
                },
            )

    def test_stopped_payload_rejects_an_unowned_file_without_unlinking_it(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            slot = root / "slot"
            slot.mkdir()
            outside = root / "original"
            outside.write_bytes(b"preserve")
            disk = slot / "disk.qcow2"
            disk.symlink_to(outside)
            archive_root = root / "retained/example"
            archive_root.mkdir(parents=True, mode=0o700)
            archive_root.chmod(0o700)
            with self.assertRaisesRegex(RuntimeError, "unsafe stopped guest file"):
                strix_pilot.dispose_stopped_payload(
                    Mock(), {"id": "example"}, slot, Mock(ROOT=root)
                )
            self.assertTrue(disk.is_symlink())
            self.assertEqual(outside.read_bytes(), b"preserve")

    def test_parallel_watcher_refills_a_slot_while_the_first_job_runs(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first, second, third = [(0, 700, job_id) for job_id in (900, 901, 902)]

            def worker(args):
                with (root / "manager.lock").open("a") as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        pass
                    else:
                        return 2
                (root / str(args.job_id)).touch()
                if args.job_id == first[2]:
                    deadline = time.monotonic() + 6
                    while not (root / str(third[2])).exists():
                        if time.monotonic() >= deadline:
                            return 2
                        time.sleep(0.02)
                return 0

            def queued(routes, cursor, exclude):
                return next(
                    (
                        candidate
                        for candidate in (second, third)
                        if candidate not in exclude
                    ),
                    None,
                )

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "light_slot_enabled", return_value=False),
                patch.object(strix_pilot, "run", side_effect=worker),
                patch.object(strix_pilot, "next_queued_job", side_effect=queued),
            ):
                statuses, repository = strix_pilot.run_parallel(
                    root / "routes.json",
                    [self.route],
                    first,
                    Event(),
                )
            self.assertEqual(statuses, {0})
            self.assertEqual(
                repository, (self.route.repository, self.route.workflow_id)
            )

    def test_incomplete_workflow_inventory_does_not_block_other_repositories(self):
        other = Route("newdarwindev/runspindle-core", 101, 201, "b" * 40)

        def inventory(_api, path, _field, filters):
            if self.route.repository in path:
                raise RoutingError("GitHub inventory pagination was incomplete")
            return [{"id": 700}] if filters["status"] == "queued" else []

        with (
            patch.object(strix_pilot, "inventory", side_effect=inventory),
            patch.object(
                strix_pilot,
                "queue_listing_api",
                side_effect=RoutingError("invalid recent listing"),
            ),
            patch.object(
                strix_pilot, "queued_jobs", return_value=(None, [{"id": 900}])
            ),
        ):
            self.assertEqual(
                strix_pilot.next_queued_job([self.route, other], 0), (1, 700, 900)
            )

    def test_light_only_search_preserves_general_queue_position(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            routes = [
                Route(f"newdarwindev/{name}", 100 + i, 200 + i, "a" * 40)
                for i, name in enumerate(
                    (
                        "runspindle-host",
                        "runspindle-core",
                        "runspindle-next-experiment",
                        "runspindle-demo-suite",
                    )
                )
            ]
            first, second, light, fourth = [(i, 700, 900 + i) for i in range(4)]
            cursors = []
            light_cursors = []

            def worker(args):
                (root / str(args.job_id)).touch()
                waiting_for = {900: 903, 901: 902, 902: 903}.get(args.job_id)
                if waiting_for is None:
                    return 0
                deadline = time.monotonic() + 12
                while not (root / str(waiting_for)).exists():
                    if time.monotonic() >= deadline:
                        return 2
                    time.sleep(0.02)
                return 0

            def queued(
                routes, cursor, exclude, *, light_only=False, active_single_runs=()
            ):
                if light_only:
                    light_cursors.append(cursor)
                    return light if light not in exclude else None
                cursors.append(cursor)
                if second not in exclude:
                    return second
                return fourth if fourth not in exclude else None

            with (
                patch.object(strix_pilot, "FLEET_STATE", root),
                patch.object(strix_pilot, "light_slot_enabled", return_value=True),
                patch.object(
                    strix_pilot,
                    "light_workflow",
                    side_effect=lambda route: route == routes[2],
                ),
                patch.object(strix_pilot, "light_slot_reserved", return_value=True),
                patch.object(strix_pilot, "run", side_effect=worker),
                patch.object(strix_pilot, "next_queued_job", side_effect=queued),
            ):
                statuses, repository = strix_pilot.run_parallel(
                    root / "routes.json",
                    routes,
                    first,
                    Event(),
                )
            self.assertEqual(cursors[:2], [1, 2])
            self.assertEqual(light_cursors[:1], [2])
            self.assertEqual(statuses, {0})
            self.assertEqual(repository, (routes[3].repository, routes[3].workflow_id))


if __name__ == "__main__":
    unittest.main()
