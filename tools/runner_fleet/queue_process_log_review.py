"""Pinned private process logs used by read-only candidate restart reviews."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .backend import digest

MARKER = "RUNSPINDLE_CANDIDATE_EVENT "


def _marker(path: Path, claim: dict[str, Any]) -> dict[str, Any]:
    if (not isinstance(claim, dict) or set(claim) != {"path", "sha256", "size"}
            or claim["path"] != str(path) or path.is_symlink() or not path.is_file()
            or not re.fullmatch(r"[0-9a-f]{64}", str(claim["sha256"]))
            or type(claim["size"]) is not int or claim["size"] <= 0
            or path.stat().st_size != claim["size"] or digest(path) != claim["sha256"]):
        raise ValueError("Pinned process log unavailable or changed")
    markers = []
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if line.startswith(MARKER):
                markers.append(json.loads(line[len(MARKER):]))
    if (digest(path) != claim["sha256"] or path.stat().st_size != claim["size"]
            or len(markers) != 1 or not isinstance(markers[0], dict)):
        raise ValueError("Exact process marker unavailable")
    return markers[0]


def read_handoff_markers(
    state_dir: str | Path, before_log: dict[str, Any], after_log: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Both logs must be pinned originals in one pre-created private trial."""
    log_root = Path(state_dir).resolve() / "candidate-process-logs"
    if (log_root.is_symlink() or not log_root.is_dir()
            or not isinstance(before_log, dict) or not isinstance(after_log, dict)
            or not isinstance(before_log.get("path"), str)
            or not isinstance(after_log.get("path"), str)):
        raise ValueError("Private process log directory unavailable")
    before_path = Path(before_log["path"])
    after_path = Path(after_log["path"])
    log_dir = before_path.parent
    if (not re.fullmatch(r"trial-[0-9a-f]{32}", log_dir.name)
            or log_dir.parent != log_root or log_dir.is_symlink()
            or not log_dir.is_dir()
            or before_path != log_dir / "before.log"
            or after_path != log_dir / "after.log"):
        raise ValueError("Pinned process logs are outside one private trial")
    return _marker(before_path, before_log), _marker(after_path, after_log)
