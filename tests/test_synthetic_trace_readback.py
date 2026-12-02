"""Rehearse fixture dependency and trace readback gates without any services."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve()
FIXTURE = SCRIPT.with_name("fixtures") / "synthetic-trace-readback.json"
CASES = {
    "verified": "verified_fixture",
    "wrong-digest": "dependency_digest_mismatch",
    "missing-notice": "dependency_notice_missing",
    "wrong-build": "build_revision_mismatch",
    "wrong-package": "package_version_mismatch",
    "ack-only": "trace_unavailable",
    "wrong-trace": "trace_mismatch",
}


def check_dependency(expected: dict[str, str], received: dict[str, str]) -> str | None:
    if not expected.get("image") or received.get("image") != expected["image"]:
        return "wrong_dependency"
    if not expected.get("digest") or received.get("digest") != expected["digest"]:
        return "dependency_digest_mismatch"
    for field in ("build_revision", "package_name", "package_version"):
        if not expected.get(field) or received.get(field) != expected[field]:
            return f"{field}_mismatch"
    if not expected.get("notice") or not received.get("notice"):
        return "dependency_notice_missing"
    if received["notice"] != expected["notice"]:
        return "dependency_notice_mismatch"
    return None


def reopen_trace(path: Path, expected: dict[str, Any]) -> str:
    try:
        with path.open("r", encoding="utf-8") as stream:
            observed = json.load(stream)
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError):
        return "trace_unavailable"
    return "verified_fixture" if observed == [expected] else "trace_mismatch"


def rehearse(scenario: str) -> dict[str, Any]:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    observed_dependency = dict(fixture["dependency"])
    trace = dict(fixture["trace"])
    if scenario == "wrong-digest":
        observed_dependency["digest"] = "sha256:" + "b" * 64
    elif scenario == "missing-notice":
        del observed_dependency["notice"]
    elif scenario == "wrong-build":
        observed_dependency["build_revision"] = "fixture-build-18"
    elif scenario == "wrong-package":
        observed_dependency["package_version"] = "1.2.4-fixture"
    outcome = check_dependency(fixture["expected_dependency"], observed_dependency)
    write_attempts = 0
    persisted = False
    with tempfile.TemporaryDirectory(prefix="synthetic-trace-") as temporary:
        root = Path(temporary)
        storage = root / "sink.json"
        if outcome is None:
            write_attempts += 1
            # Simulated acceptance and persisted bytes are deliberately separate.
            if scenario != "ack-only":
                row = (
                    {**trace, "id": "fixture-unrelated"}
                    if scenario == "wrong-trace"
                    else trace
                )
                storage.write_text(json.dumps([row]), encoding="utf-8")
            outcome = subprocess.check_output(
                [
                    sys.executable,
                    *(["-O"] if sys.flags.optimize else []),
                    "-I",
                    "-B",
                    str(SCRIPT),
                    "--readback",
                    str(storage),
                ],
                text=True,
                timeout=10,
            ).strip()
        persisted = storage.exists()
    cleared = not root.exists()
    return {
        "synthetic_only": True,
        "live_langfuse_verified": False,
        "scenario": scenario,
        "outcome": outcome,
        "write_attempts": write_attempts,
        "fixture_write_acknowledged": bool(write_attempts),
        "fixture_file_present": persisted,
        "independent_readback_verified": outcome == "verified_fixture",
        "teardown_cleared": cleared,
        "passed": (
            outcome == CASES[scenario]
            and cleared
            and write_attempts
            == (1 if scenario in {"verified", "wrong-trace", "ack-only"} else 0)
            and persisted == (scenario in {"verified", "wrong-trace"})
        ),
    }


class SyntheticTraceReadbackTests(unittest.TestCase):
    def test_cli_repeats_each_case_and_distinguishes_ack_from_readback(self) -> None:
        for case, outcome in CASES.items():
            with self.subTest(case=case):
                cmd = [
                    sys.executable,
                    *(["-O"] if sys.flags.optimize else []),
                    "-I",
                    "-B",
                    str(SCRIPT),
                    case,
                ]
                output = subprocess.check_output(cmd, text=True)
                self.assertEqual(output, subprocess.check_output(cmd, text=True))
                receipt = json.loads(output)
                self.assertTrue(receipt["passed"])
                self.assertTrue(receipt["synthetic_only"])
                self.assertFalse(receipt["live_langfuse_verified"])
                self.assertEqual(receipt["outcome"], outcome)
                self.assertEqual(
                    receipt["independent_readback_verified"], case == "verified"
                )
                self.assertTrue(receipt["teardown_cleared"])

    def test_pin_and_notice_collection_rejects_missing_and_mismatched_values(
        self,
    ) -> None:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        expected = fixture["expected_dependency"]
        self.assertIsNone(check_dependency(expected, fixture["dependency"]))
        for field in (
            "image",
            "digest",
            "build_revision",
            "package_name",
            "package_version",
            "notice",
        ):
            with self.subTest(missing_expected=field):
                incomplete = dict(expected)
                del incomplete[field]
                self.assertIsNotNone(
                    check_dependency(incomplete, fixture["dependency"])
                )
            for replacement in (None, "another-synthetic-value"):
                with self.subTest(field=field, replacement=replacement):
                    received = dict(fixture["dependency"])
                    if replacement is None:
                        del received[field]
                    else:
                        received[field] = replacement
                    self.assertIsNotNone(check_dependency(expected, received))

    def test_exact_trace_id_does_not_cover_wrong_payload_or_duplicate(self) -> None:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        trace = fixture["trace"]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "trace.json"
            for observations in ([{**trace, "payload": {}}], [trace, trace]):
                with self.subTest(observations=observations):
                    path.write_text(json.dumps(observations), encoding="utf-8")
                    self.assertEqual(reopen_trace(path, trace), "trace_mismatch")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("scenario", nargs="?", choices=CASES)
    mode.add_argument(
        "--readback", type=Path, help="independently inspect a fixture sink"
    )
    args = parser.parse_args()
    if args.readback is not None:
        expected = json.loads(FIXTURE.read_text(encoding="utf-8"))["trace"]
        print(reopen_trace(args.readback, expected))
        return 0
    receipt = rehearse(args.scenario)
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
