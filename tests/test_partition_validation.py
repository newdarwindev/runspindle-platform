"""Negative tests for exact-source aggregate CI receipts."""

from __future__ import annotations

import base64
import contextlib
import copy
import hashlib
import io
import json
import os
import platform
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable, cast
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import hygiene, python_tests  # noqa: E402
from tools import partition_validation as gate  # noqa: E402


class AggregateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest, self.inventory, self.manifest_sha, self.hygiene_sha = (
            gate.manifests()
        )
        self.image_sha = self.manifest["images"]["linux-x64"]["pins"]["sha256"]
        self.head = "a" * 40
        self.run_id = "12345"
        by_id = {x["id"]: x for x in self.inventory["checks"]}
        self.receipts = {}
        for partition in gate.PARTITIONS:
            checks = []
            for identity in self.manifest["partitions"][partition]:
                entry = by_id[identity]
                if "not_applicable" in entry:
                    checks.append(
                        {
                            "id": identity,
                            "status": "not_applicable",
                            "reason": entry["not_applicable"],
                        }
                    )
                else:
                    checks.append(
                        {
                            "id": identity,
                            "status": "passed",
                            "exit_code": 0,
                            "command_sha256": hashlib.sha256(
                                json.dumps(entry["command"]).encode()
                            ).hexdigest(),
                        }
                    )
            for check in checks:
                if check["id"] == "python-tests":
                    check["temporal_coverage"] = {
                        "mode": "required",
                        "status": "passed",
                        "started": list(python_tests.REQUIRED_IDS),
                        "passed": list(python_tests.REQUIRED_IDS),
                    }
            contract, image = gate.contract_image(self.manifest, partition)
            self.receipts[partition] = {
                "schema_version": 2,
                "platform": contract["platform"],
                "contract_sha256": gate.contract_digest(contract, image),
                "partition": partition,
                "run_id": self.run_id,
                "source_sha": self.head,
                "manifest_sha256": self.manifest_sha,
                "hygiene_sha256": self.hygiene_sha,
                "image_sha256": image["sha256"],
                "binding": {
                    "image_source_sha": image["source_sha"],
                    **{
                        k: image[k]
                        for k in (
                            "controller_sha256",
                            "recipe_sha256",
                            "tool_closure_sha256",
                        )
                    },
                },
                "source_fingerprint": "b" * 64,
                "preflight": {
                    "id": "reproducible-inputs",
                    "status": "passed",
                    "problems": [],
                }
                if partition == "quality"
                else None,
                "checks": checks,
                "status": "passed",
            }
        self.results = {x: "success" for x in gate.PARTITIONS}

    def check(
        self,
        receipts: dict[str, dict[str, Any]] | None = None,
        results: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        return gate.aggregate(
            receipts if receipts is not None else self.receipts,
            results if results is not None else self.results,
            self.manifest,
            self.inventory,
            self.manifest_sha,
            self.hygiene_sha,
            self.image_sha,
            self.head,
            self.run_id,
        )

    def test_temporal_boundary_and_forged_success_do_not_qualify(self) -> None:
        for evidence in (
            None,
            {"status": "passed"},
            {
                "mode": "boundary",
                "status": "passed",
                "started": list(python_tests.REQUIRED_IDS),
                "passed": list(python_tests.REQUIRED_IDS),
            },
        ):
            receipts = copy.deepcopy(self.receipts)
            for receipt in receipts.values():
                for check in receipt["checks"]:
                    if check["id"] == "python-tests":
                        check["temporal_coverage"] = evidence
            with self.assertRaisesRegex(ValueError, "Temporal"):
                self.check(receipts)

    def run_packed(
        self,
        edit: Callable[[dict[str, str], dict[str, dict[str, Any]]], object]
        | None = None,
        manifest: dict[str, Any] | None = None,
        fingerprint: str | None = None,
    ) -> dict[str, Any]:
        remote = set(gate.PARTITIONS) - gate.COLOCATED_EMPTY
        env = {"GITHUB_SHA": self.head, "GITHUB_RUN_ID": self.run_id}
        receipts = copy.deepcopy(self.receipts)
        for name in remote:
            env["RESULT_" + name.upper()] = "success"
            env["RECEIPT_" + name.upper()] = base64.b64encode(
                json.dumps(receipts[name]).encode()
            ).decode()
        if edit:
            edit(env, receipts)
        original = self.receipts["component"]
        instance = original["binding"] | {"image_sha256": self.image_sha}
        out = io.StringIO()
        candidate = self.manifest if manifest is None else manifest
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "argv", ["partition_validation.py", "aggregate-empty"]),
            patch.object(
                gate,
                "manifests",
                return_value=(
                    candidate,
                    self.inventory,
                    self.manifest_sha,
                    self.hygiene_sha,
                ),
            ),
            patch.object(gate, "guest_identity", return_value=instance),
            patch.object(gate, "source_sha", return_value=self.head),
            patch.object(
                hygiene,
                "source_fingerprint",
                return_value=(fingerprint or original["source_fingerprint"]),
            ),
            patch.object(gate, "observed_platform", return_value="linux/amd64"),
            patch.object(hygiene, "run_entry") as work,
            contextlib.redirect_stdout(out),
        ):
            try:
                self.assertEqual(gate.main(), 0)
            finally:
                work.assert_not_called()
        return cast(dict[str, Any], json.loads(out.getvalue()))

    def test_packed_workflow_keeps_exact_gate_coverage(self) -> None:
        self.assertEqual(self.run_packed(), self.check())

    def test_packed_workflow_rejects_missing_cancelled_or_wrong_remote_evidence(
        self,
    ) -> None:
        def wrong_receipt(
            env: dict[str, str],
            receipts: dict[str, dict[str, Any]],
            *,
            duplicate: bool,
        ) -> None:
            value = receipts["quality"] if duplicate else receipts["component"]
            if not duplicate:
                value["source_sha"] = "f" * 40
            env["RECEIPT_COMPONENT"] = base64.b64encode(
                json.dumps(value).encode()
            ).decode()

        for edit in (
            lambda env, _: env.pop("RECEIPT_COMPONENT"),
            lambda env, _: env.update(RESULT_COMPONENT="cancelled"),
            lambda env, r: wrong_receipt(env, r, duplicate=True),
            lambda env, r: wrong_receipt(env, r, duplicate=False),
            lambda env, _: env.update(
                {"RESULT_" + next(iter(gate.COLOCATED_EMPTY)).upper(): "success"}
            ),
        ):
            with self.subTest(edit=edit), self.assertRaises(gate.PartitionFailure):
                self.run_packed(edit)

    def test_packed_workflow_rejects_manifest_drift_and_local_source_mismatch(
        self,
    ) -> None:
        manifest = copy.deepcopy(self.manifest)
        name = sorted(gate.COLOCATED_EMPTY)[0]
        manifest["partitions"][name] = [manifest["partitions"]["component"].pop()]
        with self.assertRaises(gate.PartitionFailure):
            self.run_packed(manifest=manifest)
        with self.assertRaises(gate.PartitionFailure):
            self.run_packed(fingerprint="c" * 64)

    def test_packed_workflow_refuses_change_to_empty_slot_image_contract(
        self,
    ) -> None:
        manifest = copy.deepcopy(self.manifest)
        slot = sorted(gate.COLOCATED_EMPTY)[0]
        manifest["images"]["candidate"] = copy.deepcopy(manifest["images"]["linux-x64"])
        manifest["contracts"][slot]["image"] = "candidate"
        with self.assertRaises(gate.PartitionFailure):
            self.run_packed(manifest=manifest)

    def test_complete_receipts(self) -> None:
        self.assertEqual(self.check()["status"], "passed")

    def test_optional_arm64_receipt_cannot_replace_or_expand_mandatory_coverage(
        self,
    ) -> None:
        receipts = copy.deepcopy(self.receipts)
        receipts["mutation_2"]["platform"] = "linux/arm64"
        with self.assertRaisesRegex(ValueError, "mismatched"):
            self.check(receipts)
        with self.assertRaisesRegex(ValueError, "partition result"):
            self.check(self.receipts | {"arm64-installed": {}})

    def test_partition_receipt_binds_its_own_image_and_platform(self) -> None:
        for field, value in (
            ("schema_version", 1),
            ("platform", "linux/arm64"),
            ("contract_sha256", "0" * 64),
            ("image_sha256", "0" * 64),
            ("binding", {"image_source_sha": "f" * 40}),
        ):
            receipts = copy.deepcopy(self.receipts)
            receipts["mutation_2"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check(receipts)
        for field in self.receipts["mutation_2"]["binding"]:
            receipts = copy.deepcopy(self.receipts)
            receipts["mutation_2"]["binding"][field] = "0" * 64
            with self.subTest(binding=field), self.assertRaises(ValueError):
                self.check(receipts)

    def test_skipped_portable_check_or_job_is_not_success(self) -> None:
        receipts = copy.deepcopy(self.receipts)
        receipts["mutation_2"]["checks"][0]["status"] = "skipped"
        with self.assertRaises(ValueError):
            self.check(receipts)
        with self.assertRaises(ValueError):
            self.check(results=self.results | {"mutation_2": "skipped"})

    def test_missing_cancelled_and_stale(self) -> None:
        for field, value in [
            ("source_sha", "c" * 40),
            ("image_sha256", "d" * 64),
            ("manifest_sha256", "e" * 64),
            ("run_id", "999"),
        ]:
            receipts = copy.deepcopy(self.receipts)
            receipts["quality"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check(receipts)
        results = self.results | {"rust": "cancelled"}
        with self.assertRaises(ValueError):
            self.check(results=results)
        receipts = copy.deepcopy(self.receipts)
        del receipts["mutation_4"]
        with self.assertRaises(ValueError):
            self.check(receipts)

    def test_duplicate_missing_and_forged_checks(self) -> None:
        name = next(x for x in gate.PARTITIONS if self.receipts[x]["checks"])
        for change in ("missing", "duplicate", "forged"):
            receipts = copy.deepcopy(self.receipts)
            if change == "missing":
                receipts[name]["checks"].pop()
            elif change == "duplicate":
                receipts[name]["checks"].append(receipts[name]["checks"][0])
            else:
                check = next(
                    (x for x in receipts[name]["checks"] if x["status"] == "passed"),
                    None,
                )
                if check is None:
                    continue
                check["command_sha256"] = "0" * 64
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.check(receipts)

    def test_preflight_required(self) -> None:
        receipts = copy.deepcopy(self.receipts)
        receipts["quality"]["preflight"]["status"] = "failed"
        with self.assertRaises(ValueError):
            self.check(receipts)

    def test_partition_source_fingerprints_must_match(self) -> None:
        receipts = copy.deepcopy(self.receipts)
        receipts["rust"]["source_fingerprint"] = "c" * 64
        with self.assertRaisesRegex(ValueError, "source bytes differ"):
            self.check(receipts)

    def test_guest_binding_requires_observed_recipe_and_controller(self) -> None:
        image = self.manifest["images"]["linux-x64"]["pins"]
        observed = {
            "image_sha256": image["sha256"],
            "image_source_sha": image["source_sha"],
            "controller_sha256": image["controller_sha256"],
            "recipe_sha256": image["recipe_sha256"],
            "tool_closure_sha256": image["tool_closure_sha256"],
        }
        gate.validate_instance_binding(observed, image)
        observed["recipe_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "binding"):
            gate.validate_instance_binding(observed, image)
        observed["recipe_sha256"] = image["recipe_sha256"]
        observed["image_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "binding"):
            gate.validate_instance_binding(observed, image)

    def test_failure_summary_is_bounded_and_sanitized(self) -> None:
        lines = hygiene.failure_summary(
            {"checks": [{"id": "rust-test", "status": "failed", "exit_code": 2}]}
        )
        self.assertEqual(
            lines,
            [
                "hygiene failure: check=rust-test exit=2 reported=unclassified (unverified)"
            ],
        )

    def test_manifest_missing_partition_and_duplicate_coverage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "hygiene.json").write_bytes(
                (gate.ROOT / "hygiene.json").read_bytes()
            )
            manifest = copy.deepcopy(self.manifest)
            del manifest["partitions"]["mutation_4"]
            (root / "validation-partitions.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "partition manifest"):
                gate.manifests(root)
            manifest = copy.deepcopy(self.manifest)
            identity = next(x for x in gate.PARTITIONS if manifest["partitions"][x])
            manifest["partitions"][identity].append(manifest["partitions"][identity][0])
            (root / "validation-partitions.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "duplicate mandatory"):
                gate.manifests(root)


class PlatformContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest, self.inventory, self.manifest_sha, self.hygiene_sha = (
            gate.manifests()
        )

    def test_missing_or_unqualified_arm64_does_not_block_mandatory_x64(self) -> None:
        for missing in (False, True):
            manifest = copy.deepcopy(self.manifest)
            if missing:
                del manifest["arm64_installed_contract"]
            for name in (*gate.PARTITIONS, "aggregate"):
                contract, image = gate.contract_image(manifest, name)
                self.assertEqual(contract["platform"], "linux/amd64")
                self.assertEqual(image, manifest["images"]["linux-x64"]["pins"])
            with self.assertRaisesRegex(gate.UnqualifiedPlatform, "unqualified"):
                gate.contract_image(manifest, "arm64-installed")

    def test_claimed_arm64_requires_exact_verified_platform_and_image(self) -> None:
        def with_synthetic_arm64() -> dict[str, Any]:
            result = copy.deepcopy(self.manifest)
            arm = copy.deepcopy(result["images"]["linux-x64"])
            arm["platform"] = "linux/arm64"
            arm["pins"] = {
                key: ("f" * 40 if key == "source_sha" else "f" * 64)
                for key in arm["pins"]
            }
            result["images"]["synthetic-arm64"] = arm
            result["arm64_installed_contract"].update(
                qualification="pinned", image="synthetic-arm64"
            )
            return result

        for reason in ("missing", "wrong-arch", "bad-pin", "null-contract"):
            result = with_synthetic_arm64()
            if reason == "missing":
                del result["images"]["synthetic-arm64"]
            elif reason == "wrong-arch":
                result["images"]["synthetic-arm64"]["platform"] = "linux/amd64"
            elif reason == "bad-pin":
                result["images"]["synthetic-arm64"]["pins"]["source_sha"] = "bad"
            else:
                result["arm64_installed_contract"] = None
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                gate.contract_image(result, "arm64-installed")

        contract, pins = gate.contract_image(with_synthetic_arm64(), "arm64-installed")
        with patch.object(gate, "observed_platform", return_value="linux/amd64"):
            with self.assertRaises(gate.UnsupportedPlatform):
                gate.require_platform(contract)
        with patch.object(gate, "observed_platform", return_value="linux/arm64"):
            gate.require_platform(contract)
        with self.assertRaisesRegex(ValueError, "binding"):
            gate.validate_instance_binding({"image_sha256": "0" * 64}, pins)

    def test_missing_platform_qualification_or_image_never_defaults(self) -> None:
        for field in ("platform", "qualification", "image"):
            manifest = copy.deepcopy(self.manifest)
            del manifest["contracts"]["quality"][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                gate.validate_contracts(manifest)
        for field, value in (
            ("image", "unknown"),
            ("qualification", "qualified"),
            ("platform", "linux/arm64"),
            ("qualification", "unqualified"),
        ):
            manifest = copy.deepcopy(self.manifest)
            manifest["contracts"]["quality"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                gate.validate_contracts(manifest)

    def test_missing_partition_and_legacy_schema_rejected(self) -> None:
        for change in ("legacy", "missing", "aggregate", "installed_platform"):
            manifest = copy.deepcopy(self.manifest)
            if change == "legacy":
                manifest["schema_version"] = 1
            elif change == "missing":
                del manifest["contracts"]["mutation_2"]
            elif change == "aggregate":
                del manifest["aggregate_contract"]
            else:
                manifest["contracts"]["mutation_2"]["platform"] = "linux/arm64"
            with self.subTest(change=change), self.assertRaises(ValueError):
                gate.validate_contracts(manifest)

    def test_image_pins_and_platform_are_explicit(self) -> None:
        for field in self.manifest["images"]["linux-x64"]["pins"]:
            manifest = copy.deepcopy(self.manifest)
            del manifest["images"]["linux-x64"]["pins"][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                gate.validate_contracts(manifest)
        manifest = copy.deepcopy(self.manifest)
        del manifest["images"]["linux-x64"]["platform"]
        with self.assertRaises(ValueError):
            gate.validate_contracts(manifest)

    def test_execution_rejected_before_any_checks_or_metadata(self) -> None:
        for name, observed in (
            ("mutation_2", "linux/arm64"),
            ("quality", "linux/arm64"),
            ("quality", "unsupported"),
        ):
            with (
                self.subTest(name=name, observed=observed),
                patch.object(gate, "observed_platform", return_value=observed),
                patch.object(hygiene, "source_fingerprint") as fingerprint,
                patch.object(hygiene, "preflight") as preflight,
                patch.object(hygiene, "run_entry") as child,
            ):
                with self.assertRaises(ValueError):
                    gate.receipt(
                        name,
                        self.manifest,
                        self.inventory,
                        self.manifest_sha,
                        self.hygiene_sha,
                        {},
                        "a" * 40,
                        "1",
                    )
                fingerprint.assert_not_called()
                preflight.assert_not_called()
                child.assert_not_called()

    def test_observation_does_not_qualify_unknown_or_nonlinux_architecture(
        self,
    ) -> None:
        for system, machine, expected in (
            ("Linux", "x86_64", "linux/amd64"),
            ("Linux", "aarch64", "linux/arm64"),
            ("Darwin", "arm64", "unsupported"),
            ("Linux", "unknown", "unsupported"),
        ):
            with (
                patch.object(platform, "system", return_value=system),
                patch.object(platform, "machine", return_value=machine),
            ):
                self.assertEqual(gate.observed_platform(), expected)


if __name__ == "__main__":
    unittest.main()
