"""Synthetic queue-campaign checks; never touch real services, guests or accounts."""

import hashlib
import json
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, Callable, Iterator, cast
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.runner_fleet import model as _model
from tools.runner_fleet import state as _state
from tools.runner_fleet.candidate import (
    CampaignDeadline,
    CandidateBackend,
    QueueManager,
    cleanup_campaign,
    receipts,
    record_cleanup_effect,
    run_campaign,
    settle_campaign_checkpoint,
    time_budget,
    validate_plan,
    verify_executor,
    verify_image,
)
from tools.runner_fleet.manager import Manager

config = _model.config
State: Any = _state.State


def plan() -> dict[str, Any]:
    cfg = config()
    return {
        "repositories": [cfg["owner"] + "/" + r for r in cfg["repositories"]],
        "acknowledge_repository_queue": True,
        "admission_seconds": 1200,
        "cleanup_seconds": 300,
        "image_path": "/var/lib/runspindle-fleet/images/candidate-"
        + "c" * 12
        + ".qcow2",
        "image_sha256": "d" * 64,
        "image_source_sha": "c" * 40,
        "controller_sha256": "e" * 64,
        "recipe_sha256": "f" * 64,
        "tool_closure_sha256": "0" * 64,
        "execution_source_sha": "1" * 40,
        "execution_controller_sha256": "2" * 64,
    }


class PlanTests(unittest.TestCase):
    def test_guest_cleanup_boundary_is_durable_after_readback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "slots" / "0").mkdir(parents=True)
            state = State(directory)
            self.addCleanup(state.db.close)
            resource = state.reserve(
                {"repository": "runspindle-core", "id": 12},
                details={"candidate_campaign": "campaign", "runner_id": 13},
            )
            state.update(
                resource,
                "cleaning",
                cleanup_reason="job success",
                operational_status="passed",
            )
            resource = state.active()[0]
            backend = CandidateBackend(state, plan(), "campaign")
            observed = {
                "slot": 0,
                "resource_id": None,
                "ActiveState": "inactive",
                "MainPID": "0",
            }
            with (
                patch("tools.runner_fleet.candidate.Backend.destroy") as destroy,
                patch("tools.runner_fleet.candidate.ROOT", root),
                patch("tools.runner_fleet.candidate.helper", return_value=observed),
            ):
                backend.destroy(resource)
            destroy.assert_called_once()
            saved = state.active()[0]["details"]
            self.assertEqual(
                saved["candidate_cleanup_stage"], "candidate_guest_destroyed"
            )
            event = state.db.execute(
                "SELECT details FROM events WHERE kind='candidate_guest_destroyed'"
            ).fetchone()
            self.assertEqual(json.loads(event[0])["runner_id"], 13)
            with self.assertRaisesRegex(RuntimeError, "phase changed"):
                record_cleanup_effect(
                    state,
                    resource,
                    "candidate_guest_destroyed",
                    {
                        "slot": 0,
                        "runner_id": 13,
                    },
                )

    def test_acknowledged_cleanup_hold_starts_after_durable_guest_effect(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "slots" / "0").mkdir(parents=True)
            state = State(directory)
            self.addCleanup(state.db.close)
            resource = state.reserve(
                {"repository": "runspindle-core", "id": 12},
                details={
                    "candidate_campaign": "campaign",
                    "runner_id": 13,
                    "claimed_job": {"status": "completed", "conclusion": "success"},
                },
            )
            state.update(
                resource,
                "cleaning",
                cleanup_reason="job success",
                operational_status="passed",
            )
            resource = state.active()[0]
            backend = CandidateBackend(
                state, plan(), "campaign", cleanup_hold_seconds=60
            )
            observed = {
                "slot": 0,
                "resource_id": None,
                "ActiveState": "inactive",
                "MainPID": "0",
            }

            def hold(seconds: float) -> None:
                self.assertEqual(seconds, 60)
                self.assertEqual(
                    state.active()[0]["details"]["candidate_cleanup_stage"],
                    "candidate_guest_destroyed",
                )

            with (
                patch("tools.runner_fleet.candidate.Backend.destroy"),
                patch("tools.runner_fleet.candidate.ROOT", root),
                patch("tools.runner_fleet.candidate.helper", return_value=observed),
                patch(
                    "tools.runner_fleet.candidate.time.sleep", side_effect=hold
                ) as sleep,
            ):
                backend.destroy(resource)
            sleep.assert_called_once_with(60)
            self.assertTrue(backend.cleanup_hold_used)
            event = state.db.execute(
                "SELECT details FROM events WHERE kind='candidate_cleanup_hold_started'"
            ).fetchone()
            self.assertEqual(json.loads(event[0])["stage"], "candidate_guest_destroyed")

    def test_runner_removal_requires_guest_effect_first(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state = State(directory)
            self.addCleanup(state.db.close)
            resource = state.reserve(
                {"repository": "runspindle-core", "id": 12},
                details={"candidate_campaign": "campaign", "runner_id": 13},
            )
            state.update(resource, "cleaning")
            resource = state.active()[0]
            with self.assertRaisesRegex(RuntimeError, "phase changed"):
                record_cleanup_effect(
                    state,
                    resource,
                    "candidate_runner_removed",
                    {
                        "runner_id": 13,
                    },
                )
            record_cleanup_effect(
                state,
                resource,
                "candidate_guest_destroyed",
                {
                    "slot": 0,
                    "runner_id": 13,
                },
            )
            record_cleanup_effect(
                state,
                resource,
                "candidate_runner_removed",
                {
                    "runner_id": 13,
                    "registration_absent": True,
                },
            )
            self.assertEqual(
                state.active()[0]["details"]["candidate_cleanup_stage"],
                "candidate_runner_removed",
            )

    def test_settlement_retains_per_campaign_checkpoint_event(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state = State(directory)
            checkpoint = {
                "campaign_id": "a" * 32,
                "phase": "active",
                "plan_sha256": "b" * 64,
            }
            state.set(
                "candidate_campaign_checkpoint", checkpoint | {"phase": "cleaning"}
            )
            receipt = Path(directory) / ("candidate-queue-" + "a" * 32 + ".json")
            receipt.write_text("{}")
            settled = settle_campaign_checkpoint(state, checkpoint, "closed", receipt)
            self.assertEqual(state.get("candidate_campaign_checkpoint"), settled)
            row = state.db.execute(
                "SELECT details FROM events WHERE kind='candidate_checkpoint_settled'"
            ).fetchone()
            self.assertEqual(json.loads(row[0])["checkpoint"], settled)
            state.db.close()

    def test_candidate_backend_refuses_preparation_before_effects(self) -> None:
        backend = CandidateBackend(Mock(), plan(), "synthetic-campaign")
        self.assertTrue(backend.discard_ci_guest_disk)
        with (
            patch("tools.runner_fleet.candidate.verify_executor") as verify,
            patch("tools.runner_fleet.backend.Backend.create") as create,
        ):
            with self.assertRaises(ValueError):
                backend.create({}, prepare=True)
            verify.assert_not_called()
            create.assert_not_called()

    def test_exact_scope_and_bounds(self) -> None:
        p = plan()
        validate_plan(p, config())
        for key, value in [
            ("repositories", p["repositories"][:-1]),
            ("acknowledge_repository_queue", False),
            ("admission_seconds", 1201),
            ("admission_seconds", True),
            ("cleanup_seconds", 301),
            ("image_sha256", "main"),
            ("image_path", "/var/lib/runspindle-fleet/images/qualified.qcow2"),
        ]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_plan(p | {key: value}, config())

    def test_execution_requires_second_ack_before_image_or_state(self) -> None:
        with (
            patch("tools.runner_fleet.candidate.State") as state,
            patch("tools.runner_fleet.candidate.verify_image") as verify,
        ):
            with self.assertRaises(ValueError):
                run_campaign(plan(), Path("/not-real"), False)
            state.assert_not_called()
            verify.assert_not_called()

    def test_wrong_image_and_source(self) -> None:
        p = plan()
        bound = {
            k: p[k]
            for k in (
                "image_source_sha",
                "controller_sha256",
                "recipe_sha256",
                "tool_closure_sha256",
            )
        }
        with (
            patch("tools.runner_fleet.candidate.Path.is_symlink", return_value=False),
            patch("tools.runner_fleet.candidate.Path.is_file", return_value=True),
            patch(
                "tools.runner_fleet.candidate.Path.stat",
                return_value=Mock(st_uid=0, st_mode=0o444),
            ),
            patch("tools.runner_fleet.candidate.digest", return_value="0" * 64) as sha,
            patch(
                "tools.runner_fleet.candidate.image_binding", return_value=bound
            ) as bind,
        ):
            with self.assertRaises(ValueError):
                verify_image(p, Path("/synthetic"))
            bind.assert_not_called()
            sha.return_value = p["image_sha256"]
            bind.return_value = bound | {"image_source_sha": "0" * 40}
            with self.assertRaises(ValueError):
                verify_image(p, Path("/synthetic"))

    def test_image_uses_source_named_manifest_not_moving_candidate_pointer(
        self,
    ) -> None:
        p = plan()
        bound = {
            k: p[k]
            for k in (
                "image_source_sha",
                "controller_sha256",
                "recipe_sha256",
                "tool_closure_sha256",
            )
        }
        with (
            patch("tools.runner_fleet.candidate.Path.is_symlink", return_value=False),
            patch("tools.runner_fleet.candidate.Path.is_file", return_value=True),
            patch(
                "tools.runner_fleet.candidate.Path.stat",
                return_value=Mock(st_uid=0, st_mode=0o444),
            ),
            patch(
                "tools.runner_fleet.candidate.digest", return_value=p["image_sha256"]
            ),
            patch(
                "tools.runner_fleet.candidate.image_binding", return_value=bound
            ) as binding,
        ):
            verify_image(p, Path("/synthetic"))
            manifest = binding.call_args.args[1]
            self.assertEqual(
                manifest.name, "candidate-" + p["image_source_sha"] + ".json"
            )

    def test_execution_controller_is_distinct_from_image_preparation(self) -> None:
        p = plan()
        with (
            patch(
                "tools.runner_fleet.candidate.execute",
                side_effect=[Mock(stdout=p["execution_source_sha"]), Mock(stdout="")],
            ),
            patch(
                "tools.runner_fleet.candidate.binding",
                return_value={"controller_sha256": p["execution_controller_sha256"]},
            ),
        ):
            result = verify_executor(p)
        self.assertNotEqual(result["source_sha"], p["image_source_sha"])
        self.assertNotEqual(result["controller_sha256"], p["controller_sha256"])
        with (
            patch(
                "tools.runner_fleet.candidate.execute",
                side_effect=[Mock(stdout=p["image_source_sha"]), Mock(stdout="")],
            ),
            patch(
                "tools.runner_fleet.candidate.binding",
                return_value={"controller_sha256": p["controller_sha256"]},
            ),
        ):
            with self.assertRaises(ValueError):
                verify_executor(p)

    def test_unsealed_image_denied_before_hash(self) -> None:
        with (
            patch("tools.runner_fleet.candidate.Path.is_symlink", return_value=False),
            patch("tools.runner_fleet.candidate.Path.is_file", return_value=True),
            patch(
                "tools.runner_fleet.candidate.Path.stat",
                return_value=Mock(st_uid=1000, st_mode=0o644),
            ),
            patch("tools.runner_fleet.candidate.digest") as sha,
        ):
            with self.assertRaises(ValueError):
                verify_image(plan(), Path("/synthetic"))
            sha.assert_not_called()


Jobs = list[dict[str, Any]]
SelectJobs = Callable[[Jobs, Jobs, int, bool], tuple[Jobs, int]]
BaseSelectJobs = Callable[[Manager, Jobs, Jobs, int, bool], tuple[Jobs, int]]


class QueueTests(unittest.TestCase):
    def manager(
        self, directory: str | Path, clock: Callable[[], float] = lambda: 1
    ) -> QueueManager:
        m = QueueManager(
            config(), directory, Mock(plan=plan(), campaign_id="campaign"), 1200, clock
        )
        m.state.set(
            "candidate_drain_control",
            {
                "campaign_id": "campaign",
                "paused": False,
            },
        )
        self.addCleanup(m.state.db.close)
        return m

    def resource(self, m: QueueManager, phase: str = "running") -> dict[str, Any]:
        r = m.state.reserve({"repository": "runspindle-platform", "id": 10})
        m.state.update(
            r,
            phase,
            runner_id=1,
            candidate_campaign="campaign",
            candidate_sha256=plan()["image_sha256"],
        )
        return cast(dict[str, Any], m.state.active()[0])

    def test_candidate_runner_removal_records_verified_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(directory)
            resource = self.resource(manager)
            manager.state.update(resource, "cleaning")
            resource = manager.state.active()[0]
            record_cleanup_effect(
                manager.state,
                resource,
                "candidate_guest_destroyed",
                {
                    "slot": resource["slot"],
                    "runner_id": 1,
                },
            )
            with (
                patch(
                    "tools.runner_fleet.candidate.Manager.remove_registration"
                ) as remove,
                patch.object(manager, "registrations", return_value=[]),
            ):
                manager.remove_registration(resource)
            remove.assert_called_once()
            self.assertEqual(
                manager.state.active()[0]["details"]["candidate_cleanup_stage"],
                "candidate_runner_removed",
            )

    def test_cleanup_hold_allows_at_most_one_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(directory)
            manager.backend.cleanup_hold_seconds = 60
            manager.backend.cleanup_hold_used = False
            self.assertTrue(manager.can_admit())
            resource = self.resource(manager)
            self.assertFalse(manager.can_admit())
            manager.state.update(resource, "destroyed")
            manager.backend.cleanup_hold_used = True
            self.assertFalse(manager.can_admit())

    def test_candidate_video_workflow_admitted_without_expanding_normal_fleet(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            m = self.manager(directory)
            job = {
                "repository": "technical-explainer-video",
                "head_repository": "newdarwindev/technical-explainer-video",
                "head_branch": "main",
                "head_sha": "a" * 40,
                "event": "workflow_dispatch",
                "workflow_path": ".github/workflows/candidate-fleet-qualification.yml",
                "name": "strix-linux-x64",
                "labels": config()["lanes"]["strix-linux-x64"]["labels"],
                "id": 49,
            }
            base_select: BaseSelectJobs = Manager.select_jobs
            select: SelectJobs = m.select_jobs
            self.assertEqual(base_select(m, [job], [], 0, False)[0], [])
            self.assertEqual(select([job], [], 0, False)[0], [job])
            for change in (
                {"head_repository": "foreign/technical-explainer-video"},
                {"head_branch": "ci/unreviewed"},
                {"event": "pull_request"},
                {"workflow_path": ".github/workflows/fixture-ci.yml"},
                {"labels": job["labels"][:-1]},
            ):
                with self.subTest(change=change):
                    self.assertEqual(select([job | change], [], 0, False)[0], [])

    def test_candidate_inventory_carries_authoritative_source_repository(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            m = self.manager(directory)
            run = {
                "id": 21,
                "run_attempt": 1,
                "status": "queued",
                "head_sha": "a" * 40,
                "event": "workflow_dispatch",
                "head_branch": "main",
                "head_repository": {
                    "full_name": "newdarwindev/technical-explainer-video"
                },
                "path": ".github/workflows/candidate-fleet-qualification.yml",
            }
            job = {
                "id": 49,
                "status": "queued",
                "name": "strix-linux-x64",
                "labels": config()["lanes"]["strix-linux-x64"]["labels"],
            }

            def pages(path: str, key: str) -> list[dict[str, Any]]:
                if "technical-explainer-video" not in path:
                    return []
                if key == "workflow_runs" and "status=queued" in path:
                    return [run]
                return [job] if key == "jobs" else []

            with patch("tools.runner_fleet.candidate.pages", side_effect=pages):
                queue, observed = m.inventory()
            self.assertEqual(len(queue), 1)
            self.assertEqual(queue, observed)
            self.assertEqual(
                queue[0]["head_repository"], "newdarwindev/technical-explainer-video"
            )
            select: SelectJobs = m.select_jobs
            self.assertEqual(select(queue, [], 0, False)[0], queue)

    def test_competing_repository_selection_retains_policy_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            m = self.manager(directory)
            queue = [
                {
                    "repository": repo,
                    "id": index + 41,
                    "run_id": index + 51,
                    "run_attempt": 1,
                    "head_sha": "a" * 40,
                    "head_repository": "newdarwindev/" + repo,
                    "head_branch": "main",
                    "event": "workflow_dispatch",
                    "workflow_path": ".github/workflows/fleet-qualification.yml",
                    "name": "strix-linux-x64",
                    "created_at": "2026-12-07T12:00:00Z",
                    "labels": config()["lanes"]["strix-linux-x64"]["labels"],
                }
                for index, repo in enumerate(("runspindle-core", "runspindle-host"))
            ]
            select: SelectJobs = m.select_jobs
            selected, cursor = select(queue, [], 0, False)
            self.assertEqual(selected, queue)
            self.assertEqual(select(queue, [], 0, False)[0], queue)
            events = m.state.db.execute(
                "SELECT kind,details FROM events WHERE kind='candidate_selection'"
            ).fetchall()
            self.assertEqual(len(events), 1)
            snapshot = json.loads(events[0]["details"])
            self.assertEqual(snapshot["campaign_id"], "campaign")
            self.assertEqual([j["id"] for j in snapshot["queue"]], [41, 42])
            self.assertEqual([j["id"] for j in snapshot["selected"]], [41, 42])
            self.assertEqual(
                snapshot["queue"][0]["head_repository"], "newdarwindev/runspindle-core"
            )
            self.assertEqual(
                snapshot["queue"][0]["labels"],
                config()["lanes"]["strix-linux-x64"]["labels"],
            )
            self.assertEqual(snapshot["cursor_before"], 0)
            self.assertEqual(snapshot["cursor_after_policy"], cursor)
            self.assertEqual(snapshot["reservation"], "not_claimed")
            self.assertEqual(m.state.active(), [])
            oversized = [queue[index % 2] | {"id": index + 100} for index in range(101)]
            select(oversized, [], 0, False)
            self.assertEqual(
                m.state.db.execute(
                    "SELECT count(*) FROM events WHERE kind='candidate_selection'"
                ).fetchone()[0],
                1,
            )

    def test_peer_probe_needs_two_owned_running_guests(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            m = self.manager(directory)
            resources = [
                m.state.reserve(
                    {"repository": repo, "id": index + 41},
                    details={
                        "candidate_campaign": "campaign",
                        "candidate_sha256": plan()["image_sha256"],
                    },
                )
                for index, repo in enumerate(("runspindle-core", "runspindle-host"))
            ]
            for resource in resources:
                m.state.update(resource, "running")

            def ssh(resource: dict[str, Any], script: str, **_: object) -> Mock:
                if script == "true\n":
                    return Mock(returncode=0, stdout="")
                peer = 1 - resource["slot"]
                return Mock(
                    returncode=0,
                    stdout=json.dumps(
                        {
                            "peer_address": f"10.231.{peer}.2",
                            "peer_port": 22,
                            "peer_denied": True,
                        }
                    ),
                )

            cast(Mock, m.backend.ssh).side_effect = ssh

            def observe(_: str, slot: int) -> dict[str, Any]:
                resource = resources[slot]
                return {
                    "slot": slot,
                    "resource_id": resource["id"],
                    "ActiveState": "active",
                    "MainPID": "123",
                }

            with patch("tools.runner_fleet.candidate.helper", side_effect=observe):
                m.probe_peers()
                m.probe_peers()
            self.assertTrue(m.cross_guest_verified)
            self.assertEqual(m.cross_guest_attempts, 1)
            for resource in m.state.active():
                proof = resource["details"]["cross_guest_probe"]
                self.assertEqual(proof["resource_id"], resource["id"])
                self.assertTrue(proof["host_peer_ssh_reachable"])
                self.assertTrue(proof["peer_denied"])

    def test_peer_probe_failure_does_not_change_campaign_outcome(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            m = self.manager(directory)
            for index, repo in enumerate(("runspindle-core", "runspindle-host")):
                resource = m.state.reserve(
                    {"repository": repo, "id": index + 41},
                    details={
                        "candidate_campaign": "campaign",
                        "candidate_sha256": plan()["image_sha256"],
                    },
                )
                m.state.update(resource, "running")
            with patch(
                "tools.runner_fleet.candidate.helper",
                side_effect=OSError("unavailable"),
            ):
                m.probe_peers()
            self.assertFalse(m.cross_guest_verified)
            self.assertEqual(m.cross_guest_error, "OSError")
            self.assertEqual(len(m.state.active()), 2)

    def test_admission_honors_deadline_error_uncertainty_without_clearing_drain(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            m.state.set("drained", True)
            self.assertTrue(m.can_admit())
            self.assertTrue(m.state.get("drained"))
            m.clock = lambda: 1200
            self.assertFalse(m.can_admit())
            m.clock = lambda: 1
            m.state.set("error", "synthetic")
            self.assertFalse(m.can_admit())
            m.state.set("error", None)
            self.resource(m, "uncertain")
            self.assertFalse(m.can_admit())

    def test_candidate_pause_serializes_with_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            manager = self.manager(d)
            self.assertTrue(manager.can_admit())
            with manager.state.transaction():
                manager.state.db.execute(
                    "UPDATE control SET value=? WHERE key='candidate_drain_control'",
                    (json.dumps({"campaign_id": "campaign", "paused": True}),),
                )
                manager.state._event(
                    None,
                    "candidate_admission_paused",
                    {
                        "campaign_id": "campaign",
                    },
                )
            self.assertFalse(manager.can_admit())
            with self.assertRaises(_state.CandidateAdmissionPaused):
                manager.reserve_job({"repository": "runspindle-platform", "id": 44})
            self.assertEqual(manager.state.active(), [])
            self.assertEqual(
                manager.state.db.execute(
                    "SELECT count(*) FROM events WHERE kind='reserved'"
                ).fetchone()[0],
                0,
            )
            manager.tick(poll=False)
            self.assertFalse(manager.state.get("error"))
            manager.state.set(
                "candidate_drain_control",
                {
                    "campaign_id": "campaign",
                    "paused": False,
                },
            )
            resource = manager.reserve_job(
                {"repository": "runspindle-platform", "id": 44}
            )
            self.assertEqual(resource["requested_job"], 44)

    def test_single_reservation_cap_survives_destroyed_resource(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(directory)
            manager.state.set(
                "candidate_drain_control",
                {
                    "campaign_id": "campaign",
                    "paused": False,
                    "max_reservations": 1,
                    "reservations_made": 0,
                },
            )
            first = manager.reserve_job({"repository": "runspindle-platform", "id": 44})
            self.assertEqual(
                manager.state.get("candidate_drain_control")["reservations_made"], 1
            )
            manager.state.update(first, "destroyed")
            self.assertFalse(manager.can_admit())
            with self.assertRaises(_state.CandidateAdmissionPaused):
                manager.reserve_job({"repository": "runspindle-core", "id": 45})
            self.assertEqual(
                manager.state.get("candidate_drain_control")["reservations_made"], 1
            )
            self.assertEqual(manager.state.active(), [])

    def test_paused_tick_records_fresh_queued_job_without_admission(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(directory)
            manager.state.set(
                "candidate_drain_control",
                {
                    "campaign_id": "campaign",
                    "paused": True,
                    "transition_event_id": 7,
                },
            )
            queue = [
                {
                    "repository": "runspindle-platform",
                    "id": 41,
                    "run_id": 40,
                    "run_attempt": 1,
                    "head_sha": "a" * 40,
                    "head_repository": "newdarwindev/runspindle-platform",
                    "head_branch": "ci/strix-push-validation",
                    "event": "workflow_dispatch",
                    "workflow_path": ".github/workflows/fleet-qualification.yml",
                    "name": "strix-linux-x64",
                    "labels": config()["lanes"]["strix-linux-x64"]["labels"],
                    "created_at": "2026-12-07T00:00:00Z",
                    "status": "queued",
                    "runner_id": None,
                    "runner_name": None,
                }
            ]
            with patch.object(manager, "inventory", return_value=(queue, [])):
                manager.tick()
            rows = manager.state.db.execute(
                "SELECT details FROM events WHERE kind='candidate_paused_queue_observed'"
            ).fetchall()
            self.assertEqual(len(rows), 1)
            snapshot = json.loads(rows[0][0])
            self.assertEqual(snapshot["pause_event_id"], 7)
            self.assertEqual(snapshot["queue"][0]["id"], 41)
            self.assertEqual(manager.state.active(), [])
            with patch.object(manager, "inventory", return_value=(queue, [])):
                manager.tick()
            self.assertEqual(
                manager.state.db.execute(
                    "SELECT count(*) FROM events WHERE kind='candidate_paused_queue_observed'"
                ).fetchone()[0],
                1,
            )

    def test_reservation_ownership_is_atomic_before_any_guest_creation(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            r = m.reserve_job({"repository": "runspindle-platform", "id": 44})
            self.assertEqual(r["details"]["candidate_campaign"], "campaign")
            reopened = State(d)
            self.assertEqual(
                reopened.active()[0]["details"]["candidate_campaign"], "campaign"
            )
            reopened.db.close()
            cast(Mock, m.backend.create).assert_not_called()

    def test_measured_profile_is_used_for_candidate_admission_and_guest(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            job = {
                "repository": "runspindle-tether",
                "name": "strix-linux-x64",
                "id": 44,
            }
            with patch.object(Manager, "memory_available", return_value=True) as memory:
                self.assertTrue(m.memory_available("medium", []))
            memory.assert_called_once_with("medium", [])
            r = m.reserve_job(job, "medium")
            self.assertEqual(r["details"]["memory_profile"], "medium")
            m.state.update(r, "destroyed")
            unknown = m.reserve_job({"repository": "runspindle-core", "id": 45})
            self.assertEqual(unknown["details"]["memory_profile"], "full")

    def test_registration_phase_arms_conservative_independent_deadline(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            r = self.resource(m, "starting")
            m.state.update(r, "starting", boot_deadline=10**20)
            r = m.state.active()[0]
            cast(Mock, m.backend.ready).return_value = False
            m.arm_deadline = Mock()
            with patch("tools.runner_fleet.candidate.time.time", return_value=100):
                m.advance(r, [])
            self.assertEqual(
                m.state.active()[0]["details"]["candidate_job_deadline"], 1000
            )
            self.assertEqual(m.arm_deadline.call_count, 2)

    def test_normal_manager_stays_drained(self) -> None:
        from tools.runner_fleet.manager import Manager as _Manager

        Manager: Any = _Manager

        with tempfile.TemporaryDirectory() as d:
            m = Manager(config(), d, Mock())
            self.addCleanup(m.state.db.close)
            self.assertFalse(m.can_admit())

    def test_capacity_never_exceeds_two(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            jobs = [
                {
                    "repository": "runspindle-platform",
                    "id": n,
                    "labels": config()["lanes"]["strix-linux-x64"]["labels"],
                }
                for n in (1, 2, 3)
            ]
            with (
                patch.object(m, "inventory", return_value=(jobs, [])),
                patch.object(m, "memory_available", return_value=True),
            ):
                cast(Callable[[], None], m.tick)()
            self.assertEqual(len(m.state.active()), 2)
            self.assertEqual(cast(Mock, m.backend.create).call_count, 2)

    def test_actual_untrusted_claim_recorded_not_requested_identity(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            r = self.resource(m)
            job = {
                "id": 999,
                "run_id": 50,
                "run_attempt": 2,
                "head_sha": "f" * 40,
                "runner_name": r["runner_name"],
                "repository": r["repository"],
                "runner_id": 1,
                "source_trusted": False,
                "status": "in_progress",
            }
            m.advance(r, [job])
            saved = m.state.active()[0]
            self.assertTrue(m.stopping)
            self.assertEqual(saved["phase"], "uncertain")
            self.assertEqual(saved["requested_job"], 10)
            self.assertEqual(saved["details"]["claimed_job"]["id"], 999)
            report = receipts(m.state, "campaign")[0]
            self.assertEqual(report["actual_claim"]["head_sha"], "f" * 40)
            self.assertEqual(report["registered_runner_id"], 1)
            self.assertEqual(report["actual_claim"]["runner_id"], 1)
            self.assertTrue(report["runner_binding_matches"])
            self.assertEqual(report["job_steps"], [])

    def test_receipt_binds_retained_github_log_without_rewriting_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            r = self.resource(m)
            path = Path(d) / "resources" / r["id"] / "github-job.log"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"synthetic GitHub job log\n")
            first = receipts(m.state, "campaign")[0]
            self.assertEqual(first["github_job_log"]["path"], str(path))
            self.assertEqual(first["github_job_log"]["size"], path.stat().st_size)
            self.assertEqual(path.read_bytes(), b"synthetic GitHub job log\n")
            path.unlink()
            self.assertIsNone(receipts(m.state, "campaign")[0]["github_job_log"])

    def test_assignment_with_wrong_runner_identity_fences_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            manager = self.manager(d)
            resource = self.resource(manager)
            claim = {
                "id": 999,
                "repository": resource["repository"],
                "runner_name": resource["runner_name"],
                "runner_id": 42,
                "source_trusted": True,
            }
            with patch("tools.runner_fleet.manager.helper") as helper:
                manager.advance(resource, [claim])
            helper.assert_not_called()
            saved = manager.state.active()[0]
            self.assertTrue(manager.stopping)
            self.assertEqual(saved["phase"], "uncertain")
            self.assertNotIn("claimed_job", saved["details"])
            self.assertFalse(
                receipts(manager.state, "campaign")[0]["runner_binding_matches"]
            )

    def test_inventory_preserves_trust_for_admission_but_observes_other_runs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            m.cfg = m.cfg | {"repositories": ["runspindle-platform"]}
            base = {
                "status": "queued",
                "head_sha": "a" * 40,
                "head_branch": "ci/test",
                "run_attempt": 1,
                "head_repository": {"full_name": "newdarwindev/runspindle-platform"},
            }
            trusted = base | {"id": 1, "event": "push"}
            untrusted = base | {"id": 2, "event": "pull_request"}

            def listing(path: Any, key: Any) -> Any:
                if key == "workflow_runs":
                    return [trusted, untrusted] if "status=queued" in path else []
                identity = int(path.split("/")[path.split("/").index("runs") + 1])
                return [{"id": identity * 10, "status": "queued", "labels": []}]

            with patch("tools.runner_fleet.candidate.pages", side_effect=listing):
                queue, jobs = m.inventory()
            self.assertEqual([j["run_id"] for j in queue], [1])
            self.assertEqual({j["run_id"] for j in jobs}, {1, 2})

    def test_between_poll_completed_assignment_is_discovered(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            m.cfg = m.cfg | {"repositories": ["runspindle-platform"]}
            r = self.resource(m)
            observed = {
                "id": 9,
                "status": "completed",
                "head_sha": "b" * 40,
                "head_branch": "foreign",
                "run_attempt": 2,
                "event": "pull_request",
                "head_repository": {"full_name": "foreign/repo"},
            }

            def listing(path: Any, key: Any) -> Any:
                if key == "workflow_runs":
                    return [observed] if "created=" in path else []
                return [
                    {"id": 90, "status": "completed", "runner_name": r["runner_name"]}
                ]

            with patch("tools.runner_fleet.candidate.pages", side_effect=listing):
                queue, jobs = m.inventory()
            self.assertEqual(queue, [])
            self.assertEqual(jobs[0]["run_id"], 9)
            self.assertFalse(jobs[0]["source_trusted"])

    def test_watched_old_attempt_is_retained_when_successor_appears(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            m.cfg = m.cfg | {"repositories": ["runspindle-platform"]}
            m.assignment_watch["runspindle-platform"] = {(9, 1)}
            base = {
                "id": 9,
                "status": "in_progress",
                "head_sha": "b" * 40,
                "head_branch": "ci/test",
                "event": "push",
                "head_repository": {"full_name": "newdarwindev/runspindle-platform"},
            }
            paths = []

            def listing(path: Any, key: Any) -> Any:
                paths.append(path)
                if key == "workflow_runs":
                    return (
                        [base | {"run_attempt": 2}]
                        if "status=in_progress" in path
                        else []
                    )
                return [{"id": 90, "status": "completed"}]

            with (
                patch("tools.runner_fleet.candidate.pages", side_effect=listing),
                patch(
                    "tools.runner_fleet.candidate.gh",
                    return_value=base | {"run_attempt": 1},
                ),
            ):
                queue, jobs = m.inventory()
            self.assertEqual({j["run_attempt"] for j in jobs}, {1, 2})
            self.assertTrue(any("/attempts/1/jobs" in path for path in paths))
            self.assertTrue(any("/attempts/2/jobs" in path for path in paths))

    def test_advance_guest_exit_and_timeout_never_cancel_successor(self) -> None:
        for active in ("inactive", "active"):
            with self.subTest(active=active), tempfile.TemporaryDirectory() as d:
                m = self.manager(d)
                r = self.resource(m)
                m.state.update(
                    r, "running", registered_at=time.time(), diagnostic_at=time.time()
                )
                r = m.state.active()[0]
                claim = {
                    "id": 999,
                    "run_id": 88,
                    "run_attempt": 1,
                    "head_sha": "a" * 40,
                    "source_trusted": True,
                    "runner_name": r["runner_name"],
                    "repository": r["repository"],
                    "runner_id": 1,
                    "status": "in_progress",
                    "started_at": "2000-01-01T00:00:00Z",
                }
                with (
                    patch(
                        "tools.runner_fleet.candidate.gh",
                        return_value={
                            "id": 88,
                            "head_sha": "a" * 40,
                            "run_attempt": 2,
                            "status": "in_progress",
                        },
                    ) as api,
                    patch(
                        "tools.runner_fleet.manager.helper",
                        return_value={"ActiveState": active},
                    ),
                    patch.object(m, "remove_registration"),
                ):
                    m.advance(r, [claim])
                    self.assertEqual(m.state.active()[0]["phase"], "uncertain")
                    cleanup_campaign(m, "campaign")
                self.assertFalse(any(len(c.args) > 1 for c in api.call_args_list))
                cast(Mock, m.backend.destroy).assert_called_once()
                row = receipts(m.state, "campaign")[0]
                self.assertFalse(row["cleanup_verified"])
                self.assertNotEqual(row["operational_status"], "passed")

    def test_exact_attempt_guest_loss_retains_fault_review_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = self.manager(directory)
            resource = self.resource(manager)
            manager.state.update(
                resource,
                "running",
                registered_at=time.time(),
                diagnostic_at=time.time(),
                runner_id=1,
            )
            resource = manager.state.active()[0]
            claim = {
                "id": 999,
                "run_id": 88,
                "run_attempt": 1,
                "head_sha": "a" * 40,
                "source_trusted": True,
                "runner_name": resource["runner_name"],
                "repository": resource["repository"],
                "runner_id": 1,
                "status": "in_progress",
                "started_at": "2026-12-07T10:00:00Z",
            }
            lost = {
                "slot": resource["slot"],
                "resource_id": resource["id"],
                "ActiveState": "inactive",
                "MainPID": "0",
            }
            with (
                patch(
                    "tools.runner_fleet.candidate.gh",
                    return_value={
                        "id": 88,
                        "head_sha": "a" * 40,
                        "run_attempt": 1,
                    },
                ) as api,
                patch("tools.runner_fleet.manager.helper", return_value=lost),
                patch.object(manager, "remove_registration"),
            ):
                manager.advance(resource, [claim])
            self.assertFalse(any(len(call.args) > 1 for call in api.call_args_list))
            row = receipts(manager.state, "campaign")[0]
            self.assertEqual(row["phase"], "destroyed")
            self.assertEqual(row["operational_status"], "failed")
            self.assertEqual(
                row["cleanup_reason"], "forced guest termination during job"
            )
            self.assertEqual(
                row["remote_cancellation"], "not_requested_guest_cleanup_only"
            )
            self.assertIs(row["cancellation_identity_verified"], True)
            self.assertEqual(row["observed_guest"], lost)

    def test_cleanup_attempts_both_sides_preserves_uncertainty(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            self.resource(m)
            cast(Mock, m.backend.destroy).side_effect = RuntimeError(
                "uncertain termination"
            )
            with patch.object(m, "remove_registration") as remove:
                cleanup_campaign(m, "campaign")
            remove.assert_called_once()
            self.assertEqual(m.state.active()[0]["phase"], "uncertain")

    def test_foreign_resource_never_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            self.resource(m)
            cleanup_campaign(m, "different-campaign")
            cast(Mock, m.backend.destroy).assert_not_called()

    def test_cleanup_never_posts_remote_cancel_even_matching_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            r = self.resource(m)
            m.state.update(
                r,
                "running",
                claimed_job={
                    "id": 999,
                    "run_id": 88,
                    "repository": r["repository"],
                    "runner_name": r["runner_name"],
                    "runner_id": 1,
                    "run_attempt": 2,
                    "head_sha": "a" * 40,
                    "status": "in_progress",
                },
            )
            with (
                patch(
                    "tools.runner_fleet.candidate.gh",
                    return_value={
                        "id": 88,
                        "head_sha": "a" * 40,
                        "run_attempt": 2,
                        "status": "in_progress",
                    },
                ) as api,
                patch.object(m, "remove_registration"),
            ):
                cleanup_campaign(m, "campaign")
            self.assertFalse(any(len(c.args) > 1 for c in api.call_args_list))
            self.assertEqual(m.state.active(), [])

    def test_changed_attempt_is_not_cancelled_and_remains_uncertain(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            m = self.manager(d)
            r = self.resource(m)
            m.state.update(
                r,
                "running",
                claimed_job={
                    "id": 999,
                    "run_id": 88,
                    "repository": r["repository"],
                    "runner_name": r["runner_name"],
                    "runner_id": 1,
                    "run_attempt": 2,
                    "head_sha": "a" * 40,
                    "status": "in_progress",
                },
            )
            with (
                patch(
                    "tools.runner_fleet.candidate.gh",
                    return_value={
                        "id": 88,
                        "head_sha": "a" * 40,
                        "run_attempt": 3,
                        "status": "in_progress",
                    },
                ) as api,
                patch.object(m, "remove_registration"),
            ):
                cleanup_campaign(m, "campaign")
            self.assertFalse(any(len(c.args) > 1 for c in api.call_args_list))
            self.assertEqual(m.state.active()[0]["phase"], "uncertain")


class LifecycleTests(unittest.TestCase):
    def test_timer_interrupts_blocked_work_independently(self) -> None:
        with self.assertRaises(CampaignDeadline):
            with time_budget(0.01):
                time.sleep(1)

    def test_cleanup_deadline_preserves_uncertain_owned_reservation(self) -> None:
        calls = []

        @contextmanager
        def budget(seconds: float) -> Iterator[None]:
            calls.append(seconds)
            if len(calls) == 3:
                raise CampaignDeadline("synthetic cleanup deadline")
            yield

        def tick(manager: QueueManager) -> None:
            manager.reserve_job({"repository": "runspindle-platform", "id": 7})
            manager.stopping = True

        with tempfile.TemporaryDirectory() as d:
            state = State(d)
            state.set("drained", True)
            state.db.close()
            with (
                patch(
                    "tools.runner_fleet.candidate.verify_executor",
                    return_value={"source_sha": "1" * 40},
                ),
                patch("tools.runner_fleet.candidate.verify_image"),
                patch(
                    "tools.runner_fleet.candidate.idle_host",
                    return_value={"ActiveState": "inactive"},
                ),
                patch(
                    "tools.runner_fleet.candidate.protected_images",
                    return_value={"pair": "unchanged"},
                ),
                patch(
                    "tools.runner_fleet.candidate.execute",
                    return_value=Mock(stdout="ActiveState=inactive\n"),
                ),
                patch.object(QueueManager, "tick", tick),
            ):
                result = run_campaign(
                    plan(), d, True, sleep=lambda _: None, budget=budget
                )
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["reason"], "cleanup_uncertain")
            self.assertFalse(result["ready_for_operator_restore"])
            self.assertEqual(result["receipts"][0]["phase"], "uncertain")
            reopened = State(d)
            self.assertEqual(
                reopened.get("candidate_campaign_checkpoint")["phase"], "needs_recovery"
            )
            reopened.db.close()

    def test_successful_claim_with_blocked_lifecycle_cannot_pass(self) -> None:
        clock_values = iter([0, 0, 0, 1201])

        def tick(manager: QueueManager) -> None:
            r = manager.reserve_job({"repository": "runspindle-platform", "id": 7})
            manager.state.update(
                r,
                "destroyed",
                cleanup_verified=True,
                operational_status="blocked",
                claimed_job={"id": 8, "conclusion": "success", "source_trusted": True},
            )

        with tempfile.TemporaryDirectory() as d:
            state = State(d)
            state.set("drained", True)
            state.db.close()
            with (
                patch(
                    "tools.runner_fleet.candidate.verify_executor",
                    return_value={"source_sha": "1" * 40},
                ),
                patch("tools.runner_fleet.candidate.verify_image"),
                patch(
                    "tools.runner_fleet.candidate.idle_host",
                    return_value={"ActiveState": "inactive"},
                ),
                patch(
                    "tools.runner_fleet.candidate.protected_images",
                    return_value={"pair": "unchanged"},
                ),
                patch(
                    "tools.runner_fleet.candidate.execute",
                    return_value=Mock(stdout="ActiveState=inactive\n"),
                ),
                patch.object(QueueManager, "tick", tick),
            ):
                result = run_campaign(
                    plan(),
                    d,
                    True,
                    clock=lambda: next(clock_values),
                    sleep=lambda _: None,
                    budget=lambda _: nullcontext(),
                )
            self.assertEqual(result["status"], "blocked")
            self.assertTrue(result["ready_for_operator_restore"])

    def test_one_reservation_campaign_exits_after_first_cleanup(self) -> None:
        calls = []

        def tick(manager: QueueManager) -> None:
            calls.append(True)
            if len(calls) > 1:
                raise AssertionError("Single-reservation campaign polled after cleanup")
            resource = manager.reserve_job(
                {"repository": "runspindle-platform", "id": 7}
            )
            manager.state.update(
                resource,
                "destroyed",
                cleanup_verified=True,
                operational_status="blocked",
            )

        with tempfile.TemporaryDirectory() as directory:
            state = State(directory)
            state.set("drained", True)
            state.db.close()
            with (
                patch(
                    "tools.runner_fleet.candidate.verify_executor",
                    return_value={"source_sha": "1" * 40},
                ),
                patch("tools.runner_fleet.candidate.verify_image"),
                patch(
                    "tools.runner_fleet.candidate.idle_host",
                    return_value={"ActiveState": "inactive"},
                ),
                patch(
                    "tools.runner_fleet.candidate.protected_images",
                    return_value={"pair": "unchanged"},
                ),
                patch(
                    "tools.runner_fleet.candidate.execute",
                    return_value=Mock(stdout="ActiveState=inactive\n"),
                ),
                patch.object(QueueManager, "tick", tick),
            ):
                result = run_campaign(
                    plan(),
                    directory,
                    True,
                    clock=lambda: 0,
                    sleep=lambda _: None,
                    budget=lambda _: nullcontext(),
                    max_reservations=1,
                )
            self.assertEqual(len(calls), 1)
            self.assertEqual(result["reason"], "completed")
            self.assertEqual(result["max_reservations"], 1)
            reopened = State(directory)
            self.assertEqual(
                reopened.get("candidate_campaign_checkpoint")["max_reservations"], 1
            )
            self.assertEqual(
                reopened.get("candidate_drain_control")["reservations_made"], 1
            )
            reopened.db.close()

    def test_preflight_refusal_does_not_create_guest_or_change_drain(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            state = State(d)
            state.set("drained", True)
            state.db.close()
            with (
                patch(
                    "tools.runner_fleet.candidate.verify_executor",
                    return_value={"source_sha": "1" * 40},
                ),
                patch("tools.runner_fleet.candidate.verify_image"),
                patch(
                    "tools.runner_fleet.candidate.idle_host",
                    side_effect=RuntimeError("active service"),
                ),
                patch("tools.runner_fleet.candidate.CandidateBackend") as backend,
            ):
                with self.assertRaises(RuntimeError):
                    run_campaign(plan(), d, True, budget=lambda _: nullcontext())
                backend.return_value.create.assert_not_called()
            state = State(d)
            self.assertTrue(state.get("drained"))
            self.assertIsNone(state.get("candidate_campaign_checkpoint"))
            state.db.close()

    def test_unresolved_checkpoint_blocks_new_campaign_before_idle_readback(
        self,
    ) -> None:
        for phase in ("active", "needs_recovery"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as directory:
                state = State(directory)
                state.set("drained", True)
                state.set(
                    "candidate_campaign_checkpoint",
                    {
                        "schema_version": 1,
                        "campaign_id": "a" * 32,
                        "phase": phase,
                    },
                )
                state.db.close()
                with (
                    patch(
                        "tools.runner_fleet.candidate.verify_executor",
                        return_value={"source_sha": "1" * 40},
                    ),
                    patch("tools.runner_fleet.candidate.verify_image"),
                    patch("tools.runner_fleet.candidate.idle_host") as idle,
                ):
                    with self.assertRaisesRegex(RuntimeError, "requires recovery"):
                        run_campaign(
                            plan(), directory, True, budget=lambda _: nullcontext()
                        )
                    idle.assert_not_called()

    def test_closed_checkpoint_requires_retained_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state = State(directory)
            state.set("drained", True)
            state.set(
                "candidate_campaign_checkpoint",
                {
                    "schema_version": 1,
                    "campaign_id": "a" * 32,
                    "phase": "closed",
                    "receipt_sha256": "b" * 64,
                },
            )
            state.db.close()
            with (
                patch(
                    "tools.runner_fleet.candidate.verify_executor",
                    return_value={"source_sha": "1" * 40},
                ),
                patch("tools.runner_fleet.candidate.verify_image"),
                patch("tools.runner_fleet.candidate.idle_host") as idle,
            ):
                with self.assertRaisesRegex(RuntimeError, "receipt missing or changed"):
                    run_campaign(
                        plan(), directory, True, budget=lambda _: nullcontext()
                    )
                idle.assert_not_called()

    def test_shared_lock_refuses_second_owner(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            state = State(d)
            with (
                state.lock(),
                patch("tools.runner_fleet.candidate.verify_executor"),
                patch("tools.runner_fleet.candidate.verify_image"),
                patch("tools.runner_fleet.candidate.idle_host") as idle,
            ):
                with self.assertRaises(BlockingIOError):
                    run_campaign(plan(), d, True, budget=lambda _: nullcontext())
                idle.assert_not_called()
            state.db.close()

    def test_empty_queue_reports_blocked_not_qualification(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            state = State(d)
            state.set("drained", True)
            state.db.close()
            times = iter([0, 0, 0, 1201])
            observed_checkpoint = []
            observed_cleanup = []

            def tick(manager: QueueManager) -> None:
                observed_checkpoint.append(
                    manager.state.get("candidate_campaign_checkpoint")
                )

            def cleanup_probe(manager: QueueManager, campaign_id: str) -> None:
                observed_cleanup.append(
                    manager.state.get("candidate_campaign_checkpoint")
                )
                cleanup_campaign(manager, campaign_id)

            with (
                patch(
                    "tools.runner_fleet.candidate.verify_executor",
                    return_value={"source_sha": "1" * 40},
                ),
                patch("tools.runner_fleet.candidate.verify_image"),
                patch(
                    "tools.runner_fleet.candidate.idle_host",
                    return_value={"ActiveState": "inactive"},
                ),
                patch(
                    "tools.runner_fleet.candidate.protected_images",
                    return_value={"pair": "unchanged"},
                ),
                patch(
                    "tools.runner_fleet.candidate.execute",
                    return_value=Mock(stdout="ActiveState=inactive\n"),
                ),
                patch.object(QueueManager, "tick", tick),
                patch(
                    "tools.runner_fleet.candidate.cleanup_campaign",
                    side_effect=cleanup_probe,
                ),
            ):
                result = run_campaign(
                    plan(),
                    d,
                    True,
                    clock=lambda: next(times),
                    sleep=lambda _: None,
                    budget=lambda _: nullcontext(),
                )
            self.assertEqual(result["status"], "blocked")
            self.assertTrue(result["ready_for_operator_restore"])
            self.assertTrue(result["drained"])
            self.assertEqual(result["rollout_qualification"], "not_claimed")
            self.assertEqual(len(observed_checkpoint), 1)
            self.assertEqual(observed_checkpoint[0]["phase"], "active")
            self.assertEqual(
                observed_checkpoint[0]["campaign_id"], result["campaign_id"]
            )
            self.assertEqual(
                observed_checkpoint[0]["plan_sha256"], result["plan_sha256"]
            )
            self.assertEqual(
                observed_checkpoint[0]["started_unix"],
                result["checkpoint_started_unix"],
            )
            self.assertEqual(len(observed_cleanup), 1)
            self.assertEqual(observed_cleanup[0]["phase"], "cleaning")
            reopened = State(d)
            checkpoint = reopened.get("candidate_campaign_checkpoint")
            self.assertEqual(checkpoint["phase"], "closed")
            self.assertEqual(checkpoint["campaign_id"], result["campaign_id"])
            self.assertEqual(checkpoint["image_sha256"], plan()["image_sha256"])
            receipt = Path(d) / f"candidate-queue-{result['campaign_id']}.json"
            self.assertTrue(receipt.is_file())
            self.assertEqual(
                checkpoint["receipt_sha256"],
                hashlib.sha256(receipt.read_bytes()).hexdigest(),
            )
            reopened.db.close()


if __name__ == "__main__":
    unittest.main()
