"""Independent failure injection at VM/registration/cleanup boundaries."""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Callable, cast
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from runner_fleet.manager import Manager, trusted
from runner_fleet.model import config


class ManagerTests(unittest.TestCase):
    def test_normal_manager_uses_disposable_ci_disk_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager = cast(Callable[..., Manager], Manager)(config(), directory)
            self.assertTrue(manager.backend.discard_ci_guest_disk)
            manager.state.db.close()

    def manager(self, directory: str) -> tuple[Manager, Mock]:
        backend = Mock()
        backend.directory.return_value = Path(directory)
        image = Path(directory) / "fixture-image.qcow2"
        image.write_bytes(b"offline fixture image")
        backend.expected_image_reference.return_value = {
            "image_path": str(image),
            "image_sha256": "e" * 64,
        }
        manager = cast(Callable[..., Manager], Manager)(config(), directory, backend)
        return manager, backend

    def resource(self, manager: Manager, phase: str, **details: Any) -> dict[str, Any]:
        resource = manager.state.reserve(
            {"repository": "runspindle-platform", "id": 44}
        )
        manager.state.update(resource, phase, **details)
        return cast(dict[str, Any], manager.state.active()[0])

    def test_failed_isolation_never_requests_registration_token(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            resource = self.resource(
                manager, "starting", boot_deadline=time.time() + 30
            )
            backend.ready.return_value = True
            backend.isolation.side_effect = RuntimeError("canary reachable")
            with patch("runner_fleet.manager.gh") as api:
                manager.advance(resource, [])
                api.assert_not_called()
            backend.register.assert_not_called()
            self.assertEqual(manager.state.active()[0]["phase"], "uncertain")

    def test_changed_offline_input_never_requests_registration_token(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            resource = self.resource(
                manager, "starting", boot_deadline=time.time() + 30
            )
            backend.ready.return_value = True
            backend.stage_repository_inputs.side_effect = RuntimeError(
                "Pinned offline archive missing or changed"
            )
            with patch("runner_fleet.manager.gh") as api:
                manager.advance(resource, [])
                api.assert_not_called()
            backend.register.assert_not_called()
            self.assertEqual(manager.state.active()[0]["phase"], "uncertain")

    def test_failed_cleanup_preserves_capacity_until_reconciled(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            resource = self.resource(manager, "running", registered_at=time.time())
            backend.destroy.side_effect = RuntimeError("lost stop reply")
            with patch(
                "runner_fleet.manager.helper", return_value={"ActiveState": "active"}
            ):
                manager.cleanup(resource, "synthetic cancellation")
            self.assertEqual(len(manager.state.active()), 1)
            self.assertEqual(manager.state.active()[0]["phase"], "uncertain")
            backend.destroy.side_effect = None
            with (
                patch.object(manager, "remove_registration"),
                patch(
                    "runner_fleet.manager.helper",
                    return_value={"ActiveState": "inactive"},
                ),
            ):
                manager.cleanup(manager.state.active()[0], "reconcile")
            self.assertEqual(manager.state.active(), [])

    def test_cleanup_after_reopen_keeps_unbound_registrations(self) -> None:
        for retained_id, observed_id, name_matches in (
            (41, 42, True),
            (None, 42, True),
            (41, 41, False),
        ):
            with (
                self.subTest(
                    retained_id=retained_id,
                    observed_id=observed_id,
                    name_matches=name_matches,
                ),
                tempfile.TemporaryDirectory() as directory,
            ):
                manager, _ = self.manager(directory)
                resource = self.resource(manager, "cleaning", runner_id=retained_id)
                reopened, backend = self.manager(directory)
                observed = {
                    "name": resource["runner_name"]
                    if name_matches
                    else "replacement-name",
                    "id": observed_id,
                }
                with (
                    patch.object(reopened, "registrations", return_value=[observed]),
                    patch("runner_fleet.manager.gh") as api,
                    patch(
                        "runner_fleet.manager.helper",
                        return_value={"ActiveState": "inactive"},
                    ),
                ):
                    reopened.cleanup(
                        reopened.state.active()[0], "restart reconciliation"
                    )
                api.assert_not_called()
                backend.destroy.assert_called_once()
                (saved,) = reopened.state.active()
                self.assertEqual(saved["phase"], "uncertain")
                self.assertFalse(saved["details"].get("cleanup_verified", False))

    def test_cleanup_only_deletes_exact_registration_and_checks_readback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.manager(directory)
            resource = self.resource(manager, "cleaning", runner_id=41)
            exact = {"name": resource["runner_name"], "id": 41}
            replacement = exact | {"id": 42}
            path = f"repos/{config()['owner']}/runspindle-platform/actions/runners/41"
            with (
                patch.object(
                    manager, "registrations", side_effect=[[exact], [replacement], []]
                ),
                patch("runner_fleet.manager.gh", return_value=None) as api,
                patch(
                    "runner_fleet.manager.helper",
                    return_value={"ActiveState": "inactive"},
                ),
            ):
                manager.cleanup(resource, "first cleanup")
                (saved,) = manager.state.active()
                self.assertEqual(saved["phase"], "uncertain")
                manager.cleanup(saved, "reconcile absence")
            api.assert_called_once_with(path, "DELETE")
            self.assertEqual(manager.state.active(), [])

    def test_startup_blocks_on_untracked_registration_without_delete(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            orphan = {"name": "runspindle-fleet-untracked", "id": 42}
            with (
                patch.object(
                    manager,
                    "registrations",
                    side_effect=lambda repo: [orphan]
                    if repo == "runspindle-platform"
                    else [],
                ),
                patch("runner_fleet.manager.gh") as api,
                patch(
                    "runner_fleet.manager.helper",
                    return_value={"ActiveState": "inactive"},
                ),
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "untracked fleet runner registration"
                ):
                    manager.reconcile()
            api.assert_not_called()
            backend.destroy.assert_not_called()
            self.assertIn(
                "untracked fleet runner registration", manager.state.get("error")
            )
            self.assertIsNone(manager.state.get("reconciled_at"))

    def test_cleanup_reconciles_a_lost_delete_reply_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.manager(directory)
            resource = self.resource(manager, "cleaning", runner_id=41)
            observed = [{"name": resource["runner_name"], "id": 41}]

            def delete_then_lose_reply(path: str, method: str) -> None:
                self.assertTrue(path.endswith("/actions/runners/41"))
                self.assertEqual(method, "DELETE")
                observed.clear()
                raise TimeoutError("synthetic lost reply")

            reopened, _ = self.manager(directory)
            with (
                patch.object(manager, "registrations", return_value=observed),
                patch.object(reopened, "registrations", return_value=observed),
                patch(
                    "runner_fleet.manager.gh", side_effect=delete_then_lose_reply
                ) as api,
                patch(
                    "runner_fleet.manager.helper",
                    return_value={"ActiveState": "inactive"},
                ),
            ):
                manager.cleanup(resource, "first cleanup")
                (saved,) = reopened.state.active()
                self.assertEqual(saved["phase"], "uncertain")
                reopened.cleanup(saved, "restart reconciliation")
            self.assertEqual(api.call_count, 1)
            self.assertEqual(reopened.state.active(), [])

    def test_actual_claimed_job_not_requested_job_is_recorded(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            resource = self.resource(
                manager, "running", registered_at=time.time(), runner_id=1
            )
            claimed = {
                "id": 999,
                "runner_name": resource["runner_name"],
                "status": "in_progress",
                "repository": resource["repository"],
                "runner_id": 1,
            }
            with patch(
                "runner_fleet.manager.helper", return_value={"ActiveState": "active"}
            ):
                manager.advance(resource, [claimed])
            self.assertEqual(manager.state.active()[0]["requested_job"], 44)
            self.assertEqual(
                manager.state.active()[0]["details"]["claimed_job"]["id"], 999
            )

    def test_execution_deadline_cancels_and_destroys(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            resource = self.resource(
                manager, "running", registered_at=time.time() - 901, runner_id=1
            )
            job = {
                "id": 999,
                "runner_name": resource["runner_name"],
                "status": "in_progress",
                "started_at": "2000-01-01T00:00:00Z",
                "run_id": 101,
                "repository": resource["repository"],
                "runner_id": 1,
            }
            with (
                patch("runner_fleet.manager.gh") as api,
                patch(
                    "runner_fleet.manager.helper",
                    return_value={"ActiveState": "active"},
                ),
                patch.object(manager, "remove_registration"),
            ):
                manager.advance(resource, [job])
                self.assertTrue(api.call_args.args[0].endswith("/101/cancel"))
            backend.destroy.assert_called_once()
            self.assertEqual(manager.state.active(), [])

    def test_same_name_does_not_bind_a_different_repository_or_runner(self) -> None:
        for changed in (
            {"repository": "runspindle-core"},
            {"runner_id": 2},
            {"runner_id": True},
        ):
            with (
                self.subTest(changed=changed),
                tempfile.TemporaryDirectory() as directory,
            ):
                manager, backend = self.manager(directory)
                resource = self.resource(
                    manager, "running", registered_at=time.time(), runner_id=1
                )
                claim = {
                    "repository": resource["repository"],
                    "id": 999,
                    "run_id": 101,
                    "runner_name": resource["runner_name"],
                    "runner_id": 1,
                    "status": "in_progress",
                    "started_at": "2000-01-01T00:00:00Z",
                }
                with (
                    patch("runner_fleet.manager.gh") as api,
                    patch(
                        "runner_fleet.manager.helper",
                        return_value={"ActiveState": "active"},
                    ),
                    patch.object(manager, "remove_registration"),
                ):
                    cast(Callable[..., None], manager.advance)(
                        resource, [claim | changed]
                    )
                api.assert_not_called()
                backend.destroy.assert_not_called()
                saved = manager.state.active()[0]
                self.assertNotIn("claimed_job", saved["details"])
                self.assertEqual(
                    saved["phase"],
                    "running" if "repository" in changed else "uncertain",
                )

    def test_finishing_revalidates_retained_claim_after_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.manager(directory)
            resource = self.resource(manager, "running", runner_id=1)
            manager.state.update(
                resource,
                "finishing",
                finish_deadline=0,
                claimed_job={
                    "id": 999,
                    "repository": "runspindle-core",
                    "runner_name": resource["runner_name"],
                    "runner_id": 1,
                    "conclusion": "success",
                },
            )
            reopened, backend = self.manager(directory)
            with patch("runner_fleet.manager.execute") as execute:
                cast(Callable[..., None], reopened.advance)(
                    reopened.state.active()[0], []
                )
            execute.assert_not_called()
            backend.destroy.assert_not_called()
            self.assertEqual(reopened.state.active()[0]["phase"], "uncertain")

    def test_drain_and_boot_error_do_not_release_reservations(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            job = {
                "repository": "runspindle-platform",
                "id": 1,
                "labels": config()["lanes"]["strix-linux-x64"]["labels"],
            }
            with (
                patch.object(manager, "inventory", return_value=([job], [])),
                patch.object(manager, "memory_available", return_value=True),
            ):
                manager.tick()  # default drained
                backend.create.assert_not_called()
                manager.state.set("drained", False)
                backend.create.side_effect = RuntimeError("lost boot reply")
                manager.tick()
                self.assertEqual(manager.state.active()[0]["phase"], "uncertain")
                self.assertEqual(manager.state.get("peak_slots"), 1)

    def test_memory_pressure_leaves_job_queued_without_reservation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            job = {
                "repository": "runspindle-platform",
                "id": 5,
                "name": "validation / quality",
                "labels": config()["lanes"]["strix-linux-x64"]["labels"],
            }
            manager.state.set("drained", False)
            with (
                patch.object(manager, "inventory", return_value=([job], [])),
                patch.object(manager, "memory_available", return_value=False),
            ):
                manager.tick()
            backend.create.assert_not_called()
            self.assertEqual(manager.state.active(), [])

    def test_runner_uses_largest_compatible_queued_profile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            labels = config()["lanes"]["strix-linux-x64"]["labels"]
            queue = [
                {
                    "repository": "runspindle-platform",
                    "id": 5,
                    "name": "validation / quality",
                    "labels": labels,
                },
                {
                    "repository": "runspindle-core",
                    "id": 6,
                    "name": "validation / auth_3",
                    "labels": labels,
                },
            ]
            manager.state.set("drained", False)
            with (
                patch.object(manager, "inventory", return_value=(queue, [])),
                patch.object(manager, "memory_available", return_value=True) as memory,
            ):
                manager.tick()
            self.assertEqual(len(manager.state.active()), 2)
            self.assertEqual(
                sorted(call.args[0] for call in memory.call_args_list),
                ["full", "light"],
            )
            self.assertEqual(
                {
                    r["repository"]: r["details"]["memory_profile"]
                    for r in manager.state.active()
                },
                {"runspindle-platform": "light", "runspindle-core": "full"},
            )
            self.assertEqual(backend.create.call_count, 2)

    def test_same_repository_larger_job_sets_profile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.manager(directory)
            labels = config()["lanes"]["strix-linux-x64"]["labels"]
            queue = [
                {
                    "repository": "runspindle-platform",
                    "id": 5,
                    "name": "validation / quality",
                    "labels": labels,
                },
                {
                    "repository": "runspindle-platform",
                    "id": 6,
                    "name": "validation / component",
                    "labels": labels,
                },
            ]
            manager.state.set("drained", False)
            with (
                patch.object(manager, "inventory", return_value=(queue, [])),
                patch.object(manager, "memory_available", return_value=True) as memory,
            ):
                manager.tick()
            self.assertEqual(
                [call.args[0] for call in memory.call_args_list], ["medium", "medium"]
            )

    def test_old_queued_run_completion_is_watched_beyond_recent_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            resource = self.resource(manager, "running", registered_at=time.time())
            repo = "runspindle-platform"
            manager.state.set("watch_runs", {repo: [900]})
            run = {
                "id": 900,
                "event": "push",
                "head_branch": "ci/old",
                "status": "completed",
                "head_sha": "a" * 40,
                "head_repository": {"full_name": "newdarwindev/" + repo},
            }
            job = {
                "id": 901,
                "status": "completed",
                "runner_name": resource["runner_name"],
            }

            def inventory_pages(path, key):
                return [job] if path.endswith("/900/jobs") else []

            with (
                patch("runner_fleet.manager.pages", side_effect=inventory_pages),
                patch("runner_fleet.manager.gh", return_value=run) as api,
            ):
                queue, jobs = manager.inventory()
                api.assert_called_once_with(
                    "repos/newdarwindev/runspindle-platform/actions/runs/900"
                )
            self.assertEqual(queue, [])
            self.assertEqual(jobs[0]["id"], 901)
            self.assertEqual(manager.state.get("watch_runs")[repo], [])

    def test_lifecycle_ticks_do_not_allocate_twice_from_stale_queue(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, backend = self.manager(directory)
            job = {
                "repository": "runspindle-platform",
                "id": 1,
                "labels": config()["lanes"]["strix-linux-x64"]["labels"],
            }
            manager.state.set("queue", [job])
            manager.state.set("drained", False)
            manager.consumed.add(("runspindle-platform", 1))
            manager.tick(poll=False)
            backend.create.assert_not_called()

    def test_only_same_repository_main_or_ci_push_and_dispatch_are_trusted(self):
        full = "newdarwindev/runspindle-platform"
        run = {
            "event": "push",
            "head_branch": "ci/probe",
            "head_repository": {"full_name": full},
        }
        self.assertTrue(trusted(run, full))
        for change in (
            {"event": "pull_request"},
            {"head_branch": "feature/untrusted"},
            {"head_repository": {"full_name": "fork/platform"}},
        ):
            self.assertFalse(trusted(run | change, full))


if __name__ == "__main__":
    unittest.main()
