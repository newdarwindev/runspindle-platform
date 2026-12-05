#!/usr/bin/env python3
"""Dependency-free structural checks. Passing is not product acceptance."""

import hashlib
import json
import pathlib
import re

root = pathlib.Path(__file__).resolve().parents[1]
required = [
    "README.md",
    "AGENTS.md",
    "component.json",
    "specs/README.md",
    "provenance.json",
    "STATUS.json",
]
for name in required:
    assert (root / name).is_file(), f"Missing {name}"
c = json.loads((root / "component.json").read_text())
s = json.loads((root / "STATUS.json").read_text())
assert c["stage"] == "temporal_lane_candidate"
assert s["stage"] == c["stage"]
assert s["implementation"] == "partial_temporal_development_lane"
assert s["live_acceptance"] == "not_run"
p = json.loads((root / "provenance.json").read_text())
for item in p["sources"]:
    assert re.fullmatch(r"SRC-[0-9]{3}", item["source_id"])
    assert item["status"] in ["adapted_spec", "pending_review", "reference_only"]
direct_workflow_digests = {
    "validation.yml": "62f9e6cedbed35b288bc65bef09518f1448a7a0d7e2b8275f7a8ebf5431e37fa",
    "platform-ci.yml": "2a5e95c474d0958c8e3f88b71a7c903f8a15af362e5e74c633893efb62e86c6c",
}
for path in (root / ".github/workflows").glob("*.yml"):
    text = path.read_text()
    lanes = re.findall(r"^\s*runs-on:\s*(.+)$", text, re.MULTILINE)
    allowed_lanes = {
        "[self-hosted, linux, x64, runspindle-isolated, strix]",
        "[self-hosted, linux, ARM64, runspindle-isolated, macbook]",
        "[self-hosted, macOS, ARM64, runspindle-isolated, macbook]",
    }
    direct_workflow = hashlib.sha256(
        path.read_bytes()
    ).hexdigest() == direct_workflow_digests.get(path.name)
    assert lanes and (
        direct_workflow or all(lane in allowed_lanes for lane in lanes)
    ), path
    if path.name != "platform-ci.yml":
        assert "workflow_run:" not in text, path
    assert "pull_request_target:" not in text and "pull_request:" not in text, path
    assert "persist-credentials: false" in text, path
    assert "contents: read" in text, path
    for action in re.findall(r"uses:\s*([^\s]+)", text):
        assert re.fullmatch(r"[A-Za-z0-9_./-]+@[0-9a-f]{40}", action), (path, action)
    assert (
        "ubuntu-latest" not in text
        and "macos-latest" not in text
        and "windows-latest" not in text
    ), path
print(
    json.dumps(
        {
            "status": "passed",
            "evidence_class": "scaffold_structure",
            "repository": c["repository"],
            "product_acceptance": "not_run",
        },
        sort_keys=True,
    )
)
