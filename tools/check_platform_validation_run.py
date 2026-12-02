#!/usr/bin/env python3
"""Require the completed canonical Platform validation attempt for this HEAD."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import HTTPErrorProcessor, Request, build_opener

REPOSITORY = "newdarwindev/runspindle-platform"
REPOSITORY_ID = 1456482803
VALIDATION_WORKFLOW_ID = 417676339
REQUIRED_JOBS = frozenset(
    f"validation / {job}"
    for job in (
        "quality",
        "component",
        "rust",
        "mutation_1",
        "mutation_2",
        "mutation_3",
        "mutation_4",
        "strix-linux-x64",
    )
)


class InvalidEvidence(ValueError):
    pass


class NoRedirect(HTTPErrorProcessor):
    def http_response(self, request: Request, response: Any) -> Any:
        return response

    https_response = http_response


def require(condition: bool, message: str) -> None:
    if not condition:
        raise InvalidEvidence(message)


def positive(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate_source(
    event: dict[str, Any], head: str, repository: str, event_name: str
) -> tuple[int, int]:
    require(
        repository == REPOSITORY
        and event_name == "workflow_run"
        and re.fullmatch(r"[0-9a-f]{40}", head) is not None,
        "unexpected Platform workflow context",
    )
    source = event["workflow_run"]
    require(
        event["action"] == "completed"
        and source["workflow_id"] == VALIDATION_WORKFLOW_ID
        and source["path"] == ".github/workflows/validation.yml"
        and source["event"] == "push"
        and source["head_branch"] == "main"
        and source["head_sha"] == head
        and all(
            source[key]["id"] == REPOSITORY_ID
            for key in ("repository", "head_repository")
        ),
        "validation source did not match this Platform main commit",
    )
    require(
        source["status"] == "completed" and source["conclusion"] == "success",
        "canonical validation did not succeed",
    )
    run, attempt = source["id"], source["run_attempt"]
    require(positive(run) and positive(attempt), "invalid validation attempt")
    return int(run), int(attempt)


def validate_jobs(data: dict[str, Any], head: str, run: int, attempt: int) -> None:
    jobs = data["jobs"]
    require(
        isinstance(jobs, list)
        and data["total_count"] == len(jobs) == len(REQUIRED_JOBS)
        and {job["name"] for job in jobs} == REQUIRED_JOBS,
        "incomplete or unexpected validation job inventory",
    )
    require(
        all(
            job["run_id"] == run
            and job["run_attempt"] == attempt
            and job["head_sha"] == head
            and job["status"] == "completed"
            and job["conclusion"] == "success"
            and positive(job["runner_id"])
            for job in jobs
        ),
        "mandatory validation jobs did not pass on this exact attempt",
    )


def main() -> int:
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
        head = os.environ["GITHUB_SHA"]
        run, attempt = validate_source(
            event,
            head,
            os.environ["GITHUB_REPOSITORY"],
            os.environ["GITHUB_EVENT_NAME"],
        )
        request = Request(
            f"https://api.github.com/repos/{REPOSITORY}/actions/runs/{run}/attempts/{attempt}/jobs?per_page=100",
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + os.environ["PLATFORM_ACTIONS_TOKEN"],
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        limit = 2 * 1024 * 1024
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            require(response.status == 200, "GitHub job inventory unavailable")
            raw = response.read(limit + 1)
        require(len(raw) <= limit, "GitHub job inventory exceeded the read limit")
        validate_jobs(json.loads(raw), head, run, attempt)
    except InvalidEvidence as error:
        print(f"Platform validation evidence rejected: {error}", file=sys.stderr)
        return 1
    except (OSError, URLError, ValueError, TypeError, KeyError) as error:
        # Keep malformed remote data, headers, and token values out of CI output.
        print(
            f"Platform validation evidence rejected ({type(error).__name__})",
            file=sys.stderr,
        )
        return 1
    print(
        f"Verified canonical Platform validation run {run}, attempt {attempt}, at {head}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
