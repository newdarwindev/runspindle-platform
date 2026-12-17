"""Qualification scope must not inherit authority from an observation plan."""

import unittest
from typing import Any
from unittest.mock import patch

from tests.test_candidate_campaign import plan as observation_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_qualification import (
    PROTECTED_IMAGES,
    execute_qualification_campaign,
    inspect_qualification_plan,
    required_scenarios,
    validate_qualification_plan,
    verify_qualified_candidate,
)


def qualification_plan() -> dict[str, Any]:
    observation = observation_plan()
    return observation | {
        "purpose": "strix-candidate-image-qualification-v1",
        "assignment_scope": "repository-queue-not-exact-run",
        "qualification_scenarios": required_scenarios(config()),
        "qualified_pair_sha256": {name: "a" * 64 for name in PROTECTED_IMAGES},
        "image_manifest_sha256": "b" * 64,
        "workload_revisions": {
            repository: {
                "ref": "ci/strix-push-validation"
                if repository.endswith("/runspindle-platform")
                else "main",
                "sha": "a" * 40,
                "workflow_path": ".github/workflows/candidate-fleet-qualification.yml"
                if repository.endswith(
                    ("/technical-explainer-video", "/runspindle-tether")
                )
                else ".github/workflows/fleet-qualification.yml",
            }
            for repository in observation["repositories"]
        },
    }


class QualificationPlanTests(unittest.TestCase):
    def test_observation_plan_has_no_qualification_authority(self) -> None:
        with self.assertRaisesRegex(ValueError, "Distinct queue qualification"):
            validate_qualification_plan(observation_plan(), config())

    def test_exact_scope(self) -> None:
        p = qualification_plan()
        self.assertIs(validate_qualification_plan(p, config()), p)
        changes: tuple[dict[str, object], ...] = (
            {"purpose": "candidate-queue-observation"},
            {"assignment_scope": "exact-run"},
            {"qualification_scenarios": p["qualification_scenarios"][:-1]},
            {"qualification_scenarios": list(reversed(p["qualification_scenarios"]))},
            {"qualified_pair_sha256": {"qualified.qcow2": "a" * 64}},
            {"qualified_pair_sha256": {name: "z" * 64 for name in PROTECTED_IMAGES}},
            {"image_sha256": "0"},
            {"image_manifest_sha256": "z" * 64},
            {"workload_revisions": {}},
            {
                "workload_revisions": {
                    **p["workload_revisions"],
                    p["repositories"][-1]: {
                        **p["workload_revisions"][p["repositories"][-1]],
                        "workflow_path": ".github/workflows/fleet-qualification.yml",
                    },
                }
            },
            {"unreviewed_override": True},
        )
        for changed in changes:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                validate_qualification_plan(p | changed, config())

    def test_inspection_checks_real_bindings_and_never_qualifies(self) -> None:
        p = qualification_plan()
        with (
            patch(
                "tools.runner_fleet.queue_qualification.verify_qualified_candidate"
            ) as image,
            patch(
                "tools.runner_fleet.queue_qualification.verify_executor",
                return_value={"source_sha": "1" * 40},
            ) as executor,
            patch(
                "tools.runner_fleet.queue_qualification.protected_images",
                return_value=p["qualified_pair_sha256"],
            ) as protected,
        ):
            report = inspect_qualification_plan(p, config(), "/private/state")
            image.assert_called_once()
            executor.assert_called_once()
            protected.assert_called_once()
        self.assertEqual(report["qualification"], "blocked_pending_live_acceptance")
        self.assertEqual(report["image_sha256"], p["image_sha256"])

    def test_inspection_rejects_changed_rollback_pair(self) -> None:
        p = qualification_plan()
        with (
            patch("tools.runner_fleet.queue_qualification.verify_qualified_candidate"),
            patch("tools.runner_fleet.queue_qualification.verify_executor"),
            patch(
                "tools.runner_fleet.queue_qualification.protected_images",
                return_value={},
            ),
        ):
            with self.assertRaisesRegex(ValueError, "rollback pair changed"):
                inspect_qualification_plan(p, config(), "/private/state")

    def test_exact_manifest_is_source_named_and_checked_before_image(self) -> None:
        p = qualification_plan()
        with (
            patch(
                "tools.runner_fleet.queue_qualification.Path.is_symlink",
                return_value=False,
            ),
            patch(
                "tools.runner_fleet.queue_qualification.Path.is_file", return_value=True
            ),
            patch(
                "tools.runner_fleet.queue_qualification.Path.stat",
                return_value=type("S", (), {"st_uid": 0, "st_mode": 0o444})(),
            ),
            patch(
                "tools.runner_fleet.queue_qualification.digest", side_effect=["0" * 64]
            ) as sha,
            patch("tools.runner_fleet.queue_qualification.image_binding") as binding,
        ):
            with self.assertRaisesRegex(ValueError, "manifest changed"):
                verify_qualified_candidate(p, "/private/state")
            self.assertEqual(
                sha.call_args.args[0].name,
                "candidate-" + p["image_source_sha"] + ".json",
            )
            binding.assert_not_called()

    def test_live_campaign_requires_both_acknowledgments_before_reads(self) -> None:
        p = qualification_plan()
        with (
            patch(
                "tools.runner_fleet.queue_qualification.inspect_qualification_plan"
            ) as inspect,
            patch("tools.runner_fleet.queue_qualification.run_campaign") as campaign,
        ):
            for queue, scope in ((False, True), (True, False), (False, False)):
                with (
                    self.subTest(queue=queue, scope=scope),
                    self.assertRaises(ValueError),
                ):
                    execute_qualification_campaign(
                        p,
                        config(),
                        "/private/state",
                        acknowledge_repository_queue=queue,
                        acknowledge_qualification_scope=scope,
                    )
            inspect.assert_not_called()
            campaign.assert_not_called()

    def test_passing_raw_campaign_still_blocks_qualification(self) -> None:
        p = qualification_plan()
        with (
            patch(
                "tools.runner_fleet.queue_qualification.inspect_qualification_plan"
            ) as inspect,
            patch(
                "tools.runner_fleet.queue_qualification.run_campaign",
                return_value={"status": "passed", "campaign_id": "synthetic"},
            ) as campaign,
            patch(
                "tools.runner_fleet.queue_workflow_preflight.inspect_remote_workflows",
                return_value={"status": "source_preflight_passed"},
            ) as preflight,
        ):
            report = execute_qualification_campaign(
                p,
                config(),
                "/private/state",
                acknowledge_repository_queue=True,
                acknowledge_qualification_scope=True,
            )
            self.assertEqual(inspect.call_count, 2)
            preflight.assert_called_once()
            self.assertEqual(set(campaign.call_args.args[0]), set(observation_plan()))
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["observation_status"], "passed")
        self.assertEqual(report["qualification"], "blocked_pending_live_acceptance")

    def test_cleanup_fault_hold_needs_separate_ack_and_stays_bounded(self) -> None:
        p = qualification_plan()
        with (
            patch(
                "tools.runner_fleet.queue_qualification.inspect_qualification_plan"
            ) as inspect,
            patch("tools.runner_fleet.queue_qualification.run_campaign") as campaign,
        ):
            for seconds, ack in ((90, False), (91, True), (0, True), (-1, True)):
                with (
                    self.subTest(seconds=seconds, ack=ack),
                    self.assertRaises(ValueError),
                ):
                    execute_qualification_campaign(
                        p,
                        config(),
                        "/private/state",
                        acknowledge_repository_queue=True,
                        acknowledge_qualification_scope=True,
                        cleanup_hold_seconds=seconds,
                        acknowledge_cleanup_fault_interruption=ack,
                    )
            inspect.assert_not_called()
            campaign.assert_not_called()
        with (
            patch("tools.runner_fleet.queue_qualification.inspect_qualification_plan"),
            patch(
                "tools.runner_fleet.queue_workflow_preflight.inspect_remote_workflows",
                return_value={"status": "source_preflight_passed"},
            ),
            patch(
                "tools.runner_fleet.queue_qualification.run_campaign",
                return_value={"status": "blocked", "campaign_id": "synthetic"},
            ) as campaign,
        ):
            execute_qualification_campaign(
                p,
                config(),
                "/private/state",
                acknowledge_repository_queue=True,
                acknowledge_qualification_scope=True,
                cleanup_hold_seconds=60,
                acknowledge_cleanup_fault_interruption=True,
            )
            self.assertEqual(campaign.call_args.kwargs["cleanup_hold_seconds"], 60)

    def test_single_reservation_trial_requires_separate_ack(self) -> None:
        p = qualification_plan()
        with (
            patch(
                "tools.runner_fleet.queue_qualification.inspect_qualification_plan"
            ) as inspect,
            patch("tools.runner_fleet.queue_qualification.run_campaign") as campaign,
        ):
            for trial, ack in ((True, False), (False, True)):
                with (
                    self.subTest(trial=trial, ack=ack),
                    self.assertRaisesRegex(ValueError, "single-reservation"),
                ):
                    execute_qualification_campaign(
                        p,
                        config(),
                        "/private/state",
                        acknowledge_repository_queue=True,
                        acknowledge_qualification_scope=True,
                        single_reservation_trial=trial,
                        acknowledge_single_reservation_trial=ack,
                    )
            inspect.assert_not_called()
            campaign.assert_not_called()
        with (
            patch("tools.runner_fleet.queue_qualification.inspect_qualification_plan"),
            patch(
                "tools.runner_fleet.queue_workflow_preflight.inspect_remote_workflows",
                return_value={"status": "source_preflight_passed"},
            ),
            patch(
                "tools.runner_fleet.queue_qualification.run_campaign",
                return_value={"status": "blocked", "campaign_id": "synthetic"},
            ) as campaign,
        ):
            execute_qualification_campaign(
                p,
                config(),
                "/private/state",
                acknowledge_repository_queue=True,
                acknowledge_qualification_scope=True,
                single_reservation_trial=True,
                acknowledge_single_reservation_trial=True,
            )
            self.assertEqual(campaign.call_args.kwargs["max_reservations"], 1)

    def test_blocked_remote_sources_never_register_candidate_runners(self) -> None:
        p = qualification_plan()
        with (
            patch("tools.runner_fleet.queue_qualification.inspect_qualification_plan"),
            patch(
                "tools.runner_fleet.queue_workflow_preflight.inspect_remote_workflows",
                return_value={"status": "blocked"},
            ),
            patch("tools.runner_fleet.queue_qualification.run_campaign") as campaign,
        ):
            with self.assertRaisesRegex(
                ValueError, "remote qualification workflow preflight blocked"
            ):
                execute_qualification_campaign(
                    p,
                    config(),
                    "/private/state",
                    acknowledge_repository_queue=True,
                    acknowledge_qualification_scope=True,
                )
            campaign.assert_not_called()


if __name__ == "__main__":
    unittest.main()
