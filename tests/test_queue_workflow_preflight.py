"""Read-only remote workflow preflight rejects stale and unroutable sources."""

import base64
import unittest
from typing import Any

from tests.test_queue_qualification_plan import qualification_plan
from tools.runner_fleet.model import config
from tools.runner_fleet.queue_workflow_preflight import inspect_remote_workflows


def source(
    *, push: bool = False, labels: str | None = None, validation: bool = True
) -> str:
    labels = labels or "[self-hosted, linux, x64, runspindle-isolated, strix]"
    trigger = "push: {branches: ['ci/*']}" if push else "workflow_dispatch:"
    name = "validation / strix-linux-x64" if push else "strix-linux-x64"
    step = (
        "    - name: Run implemented validation\n      run: python3 tools/validate.py\n"
        if validation
        else ""
    )
    return (
        f"name: sample\non:\n  {trigger}\npermissions:\n  contents: read\n"
        "jobs:\n  strix-linux-x64:\n"
        f"    name: {name}\n    runs-on: {labels}\n    timeout-minutes: 15\n"
        "    steps:\n"
        "    - uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683\n"
        "      with:\n        persist-credentials: false\n" + step
    )


class WorkflowPreflightTests(unittest.TestCase):
    def inspect(
        self,
        *,
        stale: set[str] | None = None,
        missing: set[str] | None = None,
        dynamic: set[str] | None = None,
    ) -> dict[str, Any]:
        plan = qualification_plan()
        stale, missing, dynamic = (
            set(stale or ()),
            set(missing or ()),
            set(dynamic or ()),
        )

        def read(path: str) -> dict[str, Any]:
            repository = "/".join(path.split("/")[1:3])
            if "/git/ref/" in path:
                sha = plan["workload_revisions"][repository]["sha"]
                return {"object": {"sha": "f" * 40 if repository in stale else sha}}
            if repository in missing:
                raise RuntimeError("GitHub 404")
            push = (
                path.split("/contents/")[1].split("?")[0]
                == ".github/workflows/validation.yml"
            )
            body = source(
                push=push,
                labels="run-specific-${{ github.run_id }}"
                if repository in dynamic
                else None,
            )
            return {
                "type": "file",
                "encoding": "base64",
                "content": base64.b64encode(body.encode()).decode(),
            }

        return inspect_remote_workflows(plan, config(), read=read)

    def test_exact_sources_are_preflight_only(self) -> None:
        report = self.inspect()
        self.assertEqual(report["status"], "source_preflight_passed")
        self.assertEqual(report["qualification"], "not_claimed")
        self.assertEqual(len(report["checks"]), 11)

    def test_stale_missing_and_dynamic_workflows_block(self) -> None:
        repositories = qualification_plan()["repositories"]
        report = self.inspect(
            stale={repositories[0]},
            missing={repositories[1]},
            dynamic={repositories[2]},
        )
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(
            [item["status"] for item in report["checks"][:3]], ["blocked"] * 3
        )


if __name__ == "__main__":
    unittest.main()
