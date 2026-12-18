"""Shadow-collect an operator snapshot from signed Strix and cached GitHub facts."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import socket
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .queue_snapshot import (
    MAX_INPUT_BYTES,
    MAX_ROWS,
    MAX_SLOTS,
    SnapshotError,
    atomic_export,
    load_observation,
    object_pairs,
    snapshot,
    utc_string,
    utc_time,
)

ROOT = Path("/var/lib/runspindle-fleet")
STATE = Path("/home/standard/.local/state/runspindle-fleet")
SELECTOR = Path("/etc/runspindle-fleet/serial-release.json")
RELEASES = Path("/opt/runspindle-fleet/serial-releases")
ROUTES = STATE / "direct-routes-platform-node24-20261215.json"
RUNTIME = ROOT / "serial-service-v1"
WITNESS = ROOT / "serial-witness-v1"
PREFIX = b"runspindle/strix-serial-release/v1\0"
HEX64 = re.compile(r"[0-9a-f]{64}")
RESOURCE = re.compile(r"[0-9a-f]{32}")
RELEASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,79}")
SHA = re.compile(r"[0-9a-f]{40}")
AGGREGATE = "validation / strix-linux-x64"


def require(condition: object, message: str) -> None:
    if not condition:
        raise SnapshotError(message)


def read_owned(path: Path, *, owner: int, limit: int = MAX_INPUT_BYTES) -> bytes:
    opened = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(opened, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == owner
            and before.st_nlink == 1
            and not before.st_mode & 0o022
            and 0 <= before.st_size <= limit,
            "untrusted source file metadata",
        )
        raw = stream.read(limit + 1)
        after = path.lstat()
        require(
            before.st_ino == after.st_ino
            and before.st_dev == after.st_dev
            and before.st_ctime_ns == after.st_ctime_ns
            and len(raw) == after.st_size == before.st_size,
            "source file changed during sample",
        )
        return raw


def root_directories(path: Path) -> None:
    require(path.resolve(strict=True) == path, "release path alias")
    for parent in path.parents:
        value = parent.lstat()
        require(
            stat.S_ISDIR(value.st_mode)
            and value.st_uid == 0
            and not value.st_mode & 0o022,
            "untrusted release directory",
        )


def canonical(value: object) -> bytes:
    return (json.dumps(value, separators=(",", ":"), sort_keys=True) + "\n").encode()


def parse_canonical(raw: bytes) -> dict[str, Any]:
    decoded = json.loads(raw, object_pairs_hook=object_pairs)
    if not isinstance(decoded, dict) or canonical(decoded) != raw:
        raise SnapshotError("noncanonical selected record")
    return decoded


def match_selector(
    selector_raw: bytes, package_raw: bytes, signature: bytes, witness: bytes
) -> dict[str, Any]:
    selector = parse_canonical(selector_raw)
    digest = hashlib.sha256(package_raw).hexdigest()
    require(
        set(selector) == {"release", "public", "epoch", "digest"}
        and selector["digest"] == digest
        and witness == selector_raw,
        "selector, release and independent release witness differ",
    )
    api = importlib.import_module("cryptography.hazmat.primitives.asymmetric.ed25519")
    try:
        api.Ed25519PublicKey.from_public_bytes(
            bytes.fromhex(selector["public"])
        ).verify(signature, PREFIX + package_raw)
    except Exception:
        raise SnapshotError("selected release signature not verified") from None
    package = parse_canonical(package_raw)
    require(
        package.get("host") == "kali-strix1"
        and package.get("owner") == 329000935
        and package.get("slots") == list(range(MAX_SLOTS))
        and package.get("release") == selector["release"]
        and type(package.get("epoch")) is int
        and package["epoch"] == selector["epoch"] > 0,
        "selected release scope mismatch",
    )
    return package


def signed_inputs() -> tuple[bytes, dict[str, Any], list[dict[str, Any]]]:
    require(socket.gethostname().split(".")[0] == "kali-strix1", "wrong host")
    root_directories(SELECTOR)
    initial = read_owned(SELECTOR, owner=0)
    selector = parse_canonical(initial)
    name, digest = selector.get("release"), selector.get("digest")
    if not isinstance(name, str) or not RELEASE.fullmatch(name):
        raise SnapshotError("invalid release name")
    if not isinstance(digest, str) or not HEX64.fullmatch(digest):
        raise SnapshotError("invalid release digest")
    manifest = RELEASES / name / "release.json"
    witness = RUNTIME / (digest + ".json")
    root_directories(manifest)
    root_directories(witness)
    package = match_selector(
        initial,
        read_owned(manifest, owner=0),
        read_owned(manifest.with_suffix(".sig"), owner=0, limit=64),
        read_owned(witness, owner=0),
    )
    require(ROUTES.resolve(strict=True) == ROUTES, "route path alias")
    routes_raw = read_owned(ROUTES, owner=STATE.stat().st_uid)
    require(
        hashlib.sha256(routes_raw).hexdigest() == package.get("routes"),
        "route inventory digest mismatch",
    )
    routes = json.loads(routes_raw, object_pairs_hook=object_pairs)
    if not isinstance(routes, list) or not 0 < len(routes) <= 100:
        raise SnapshotError("invalid signed route inventory")
    return initial, package, routes


def selected_route(
    run: dict[str, Any], blob: object, source: object, routes: list[dict[str, Any]]
) -> tuple[str, bool]:
    repo, head_repo = run.get("repository"), run.get("head_repository")
    if not isinstance(repo, dict) or not isinstance(head_repo, dict):
        return "unknown", False
    name, repo_id = repo.get("full_name"), repo.get("id")
    head, branch = run.get("head_sha"), run.get("head_branch")
    if (
        type(repo_id) is not int
        or repo_id != head_repo.get("id")
        or name != head_repo.get("full_name")
        or not isinstance(head, str)
        or not SHA.fullmatch(head)
        or not isinstance(branch, str)
        or run.get("event") != "push"
    ):
        return "unknown", False
    active = [
        row
        for row in routes
        if row.get("repository") == name and row.get("repository_id") == repo_id
    ]
    matches = [
        row for row in active if row.get("workflow_id") == run.get("workflow_id")
    ]
    if not active:
        return "unknown", True
    if not matches:
        return "unmatched", True
    if len(matches) != 1 or not isinstance(blob, str) or not SHA.fullmatch(blob):
        return "unknown", True
    expected = matches[0]
    hashes = [expected["workflow_blob"], *expected.get("additional_workflow_blobs", [])]
    if blob not in hashes:
        return "unmatched", True
    if not isinstance(source, str) or len(source) > 131072:
        return "unknown", True
    raw = source.encode("utf-8")
    blob_bytes = ("blob " + str(len(raw)) + "\0").encode() + raw
    if hashlib.sha1(blob_bytes).hexdigest() != blob:
        return "unknown", True
    if branch != "main" and not re.fullmatch(
        r"ci/strix-pr-[1-9][0-9]*-" + head, branch
    ):
        return "unknown", True
    return "matched", True


def classify_dependencies(source: str, run_rows: list[dict[str, Any]]) -> None:
    """Read only literal names/needs from an exact signed workflow blob."""
    try:
        yaml = importlib.import_module("yaml")
        spec = yaml.safe_load(source)
    except Exception:
        return  # Optional/parser failures are not evidence of eligibility.
    if not isinstance(spec, dict) or not isinstance(spec.get("jobs"), dict):
        return
    graph = spec["jobs"]
    if len(graph) > 64:
        return
    by_name: dict[str, dict[str, Any]] = {}
    for row in run_rows:
        if not row["identity_verified"] or row["name"] in by_name:
            return
        by_name[row["name"]] = row

    budget = 2048

    def prerequisite(key: str, visited: frozenset[str]) -> str:
        nonlocal budget
        budget -= 1
        if budget < 0:
            return "unknown"
        entry = graph.get(key)
        if key in visited or not isinstance(entry, dict):
            return "unknown"
        name = entry.get("name", key)
        if not isinstance(name, str) or "${{" in name or "strategy" in entry:
            return "unknown"
        row = by_name.get(name)
        if row is None:
            return "unknown"
        if row["github_state"] != "completed":
            return "waiting"
        if row["github_conclusion"] != "success":
            return "invalid"
        return dependencies(entry, visited | {key})

    def dependencies(entry: dict[str, Any], visited: frozenset[str]) -> str:
        keys = entry.get("needs", [])
        if isinstance(keys, str):
            keys = [keys]
        if (
            not isinstance(keys, list)
            or len(keys) > 64
            or not all(isinstance(key, str) for key in keys)
        ):
            return "unknown"
        values = {prerequisite(key, visited) for key in keys}
        for priority in ("unknown", "invalid", "waiting"):
            if priority in values:
                return priority
        return "ready"

    for key, entry in graph.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        name = entry.get("name", key)
        if not isinstance(name, str) or name not in by_name:
            continue
        by_name[name]["dependencies"] = dependencies(entry, frozenset({key}))


def cached_jobs(
    value: Any, routes: list[dict[str, Any]]
) -> tuple[bool, dict[int, dict[str, Any]]]:
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise SnapshotError("unsupported GitHub cache schema")
    runs = value.get("runs")
    if not isinstance(runs, list) or len(runs) > MAX_ROWS:
        raise SnapshotError("invalid cached workflow inventory")
    rows: dict[int, dict[str, Any]] = {}
    complete = value.get("inventory_complete") is True and sorted(
        set(row["repository"] for row in routes)
    ) == value.get("complete_repositories")
    for item in runs:
        run, pages = item["run"], item["job_pages"]
        route, identity = selected_route(
            run, item.get("workflow_blob"), item.get("workflow_source"), routes
        )
        if not isinstance(pages, list) or not 0 < len(pages) <= 5:
            raise SnapshotError("invalid cached job pages")
        seen: set[int] = set()
        expected = pages[0]["total_count"]
        if type(expected) is not int or not 0 <= expected <= MAX_ROWS:
            raise SnapshotError("invalid cached job count")
        for page in pages:
            jobs = page.get("jobs")
            if (
                page.get("total_count") != expected
                or not isinstance(jobs, list)
                or len(jobs) > 100
            ):
                raise SnapshotError("cached job pagination inconsistent")
            for job in jobs:
                number = job.get("id")
                if type(number) is not int or number in rows or len(rows) >= MAX_ROWS:
                    raise SnapshotError("cached job identity or bounds mismatch")
                seen.add(number)
                exact = identity and (
                    job.get("run_id") == run.get("id")
                    and job.get("run_attempt") == run.get("run_attempt")
                    and job.get("head_sha") == run.get("head_sha")
                )
                rows[number] = {
                    "repository": run["repository"]["full_name"],
                    "workflow_id": run["workflow_id"],
                    "head_sha": run["head_sha"],
                    "run_id": run["id"],
                    "attempt": run["run_attempt"],
                    "job_id": number,
                    "name": job["name"],
                    "github_state": job["status"],
                    "github_conclusion": job.get("conclusion"),
                    "identity_verified": exact,
                    "route": route,
                    "aggregate": route == "matched" and job["name"] == AGGREGATE,
                    "github_runner_id": job.get("runner_id"),
                }
        if route == "matched" and len(seen) == expected:
            classify_dependencies(
                item["workflow_source"], [rows[number] for number in seen]
            )
        complete = complete and len(seen) == expected
    return complete, rows


def ledger_snapshot(
    db_path: Path, package: dict[str, Any], jobs: dict[int, dict[str, Any]]
) -> tuple[list[sqlite3.Row], dict[int, list[sqlite3.Row]]]:
    require(db_path.resolve(strict=True) == db_path, "ledger path alias")
    st = db_path.stat()
    require(
        stat.S_ISREG(st.st_mode)
        and st.st_nlink == 1
        and not st.st_mode & 0o077
        and [st.st_dev, st.st_ino, st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)]
        == package["ledger"]["fleet.sqlite"],
        "ledger identity does not match selected release",
    )
    job_rows: dict[int, list[sqlite3.Row]] = {}
    with closing(
        sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        active = db.execute(
            "SELECT id, slot FROM resources WHERE phase != 'destroyed' LIMIT 5"
        ).fetchall()
        require(len(active) <= MAX_SLOTS, "unexpected live resource count")
        if jobs:
            placeholders = ",".join("?" for _ in jobs)
            # SQL structure is only a bounded series of literal placeholders.
            for row in db.execute(
                "SELECT id, repository, slot, requested_job, phase, "
                "CASE WHEN length(details) <= 32768 THEN details END AS details "
                "FROM resources WHERE requested_job IN ("
                + placeholders
                + ") LIMIT 1001",
                tuple(jobs),
            ):
                require(
                    sum(len(v) for v in job_rows.values()) < 1000,
                    "too many ledger matches",
                )
                job_rows.setdefault(row["requested_job"], []).append(row)
    return active, job_rows


UNIT_PROPERTIES = (
    "Id",
    "LoadState",
    "ActiveState",
    "SubState",
    "MainPID",
    "ControlPID",
    "ControlGroup",
    "NRestarts",
    "InvocationID",
)
CGROUPS = Path("/sys/fs/cgroup/system.slice")


def unit_state(fields: dict[str, str], unit: str, cgroup_present: bool) -> str:
    require(
        set(fields) == set(UNIT_PROPERTIES) and fields["Id"] == unit,
        "CI VM unit read incomplete",
    )
    kind = fields["LoadState"]
    if (
        kind in {"loaded", "not-found"}
        and fields["ActiveState"] == "inactive"
        and fields["SubState"] == "dead"
        and fields["MainPID"] == fields["ControlPID"] == "0"
        and not fields["ControlGroup"]
        and fields["NRestarts"] == "0"
        and not cgroup_present
    ):
        return "free"
    if (
        kind == "loaded"
        and fields["ActiveState"] == "active"
        and fields["SubState"] == "running"
        and fields["ControlPID"] == fields["NRestarts"] == "0"
        and int(fields["MainPID"]) > 1
        and RESOURCE.fullmatch(fields["InvocationID"])
        and fields["ControlGroup"] == "/system.slice/" + unit
        and cgroup_present
    ):
        return "active"
    return "quarantined"


def unit_slots() -> tuple[dict[int, str], dict[int, dict[str, str]]]:
    result: dict[int, str] = {}
    fingerprints: dict[int, dict[str, str]] = {}
    require(CGROUPS.is_dir(), "CI VM cgroup visibility unavailable")
    for slot in range(MAX_SLOTS):
        unit = f"runspindle-vm-{slot}.service"
        ret = subprocess.run(
            [
                "/usr/bin/systemctl",
                "--no-pager",
                "show",
                unit,
                "--property=" + ",".join(UNIT_PROPERTIES),
            ],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
        fields = dict(line.split("=", 1) for line in ret.stdout.splitlines())
        try:
            (CGROUPS / unit).lstat()
            present = True
        except FileNotFoundError:
            present = False
        result[slot] = unit_state(fields, unit, present)
        fingerprints[slot] = fields | {"cgroup_present": str(present)}
    return result, fingerprints


def reconcile_slots(
    active: list[sqlite3.Row], units: dict[int, str]
) -> list[dict[str, Any]]:
    slots = [row["slot"] for row in active]
    require(
        len(slots) == len(set(slots))
        and all(type(slot) is int and slot in units for slot in slots),
        "duplicate or out-of-range active claim",
    )
    return [
        {
            "id": slot,
            "state": state
            if ((state == "active") == (slot in slots))
            else "quarantined",
        }
        for slot, state in sorted(units.items())
    ]


def match_witness(
    row: dict[str, Any],
    resource: str,
    slot: int,
    generation: str,
    start: bytes,
    stop: bytes,
) -> None:
    before, after = json.loads(start), json.loads(stop)
    for proof, phase in ((before, "start"), (after, "stop")):
        require(
            all(
                proof.get(key) == value
                for key, value in (
                    ("phase", phase),
                    ("run", row["run_id"]),
                    ("job", row["job_id"]),
                    ("attempt", row["attempt"]),
                    ("slot", slot),
                    ("resource", resource),
                    ("generation", generation),
                )
            ),
            "witness scope differs",
        )
    require(
        all(
            before.get(key) == after.get(key) and before.get(key) is not None
            for key in ("invocation", "pid", "reservation", "boot")
        )
        and isinstance(before.get("monotonic_us"), int)
        and isinstance(after.get("monotonic_us"), int)
        and before["monotonic_us"] < after["monotonic_us"]
        and after.get("start_digest") == hashlib.sha256(start).hexdigest(),
        "witness chain differs",
    )


def add_local_facts(
    row: dict[str, Any], receipts: list[sqlite3.Row], units: dict[int, str]
) -> None:
    if row["route"] != "matched" or not row["identity_verified"] or len(receipts) != 1:
        return
    ledger = receipts[0]
    if not ledger["details"]:
        return
    details = json.loads(ledger["details"])
    request, claim = (
        details.get("requested_source", {}),
        details.get("serial_claim", {}),
    )
    slot, resource = ledger["slot"], ledger["id"]
    generation = claim.get("generation")
    # The protected ledger stores a short name. Canonicalize it only against
    # the already matched full signed route and the exact durable claim.
    _, short_name = row["repository"].split("/", 1)
    if (
        ledger["repository"] not in (row["repository"], short_name)
        or claim.get("repository") not in (row["repository"], short_name)
        or any(
            claim.get(key) != value
            for key, value in (
                ("id", row["job_id"]),
                ("run_id", row["run_id"]),
                ("attempt", row["attempt"]),
                ("workflow_id", row["workflow_id"]),
                ("head_sha", row["head_sha"]),
                ("slot", slot),
            )
        )
        or request.get("head_sha") != row["head_sha"]
        or request.get("run_id") != row["run_id"]
        or details.get("workflow_id") != row["workflow_id"]
        or type(details.get("runner_id")) is not int
        or details["runner_id"] != row.get("github_runner_id")
        or not isinstance(resource, str)
        or not RESOURCE.fullmatch(resource)
        or not isinstance(generation, str)
        or not RESOURCE.fullmatch(generation)
    ):
        return
    if row["github_state"] == "in_progress" and ledger["phase"] == "running":
        row["execution_verified"] = units.get(slot) == "active"
    if row["github_state"] == "completed" and ledger["phase"] == "destroyed":
        if (
            details.get("guest_payload_disposal_complete") is not True
            or details.get("retention_custody_verified") is not True
            or details.get("pilot_result", {}).get("cleanup") != "verified"
        ):
            return
        try:
            start, stop = (
                WITNESS / f"{resource}.{phase}.json" for phase in ("start", "stop")
            )
            root_directories(start)
            match_witness(
                row,
                resource,
                slot,
                generation,
                read_owned(start, owner=0, limit=32768),
                read_owned(stop, owner=0, limit=32768),
            )
        except (OSError, ValueError):
            return
        row["teardown"] = "verified"


def collect(value: Any) -> dict[str, Any]:
    begin = datetime.now(timezone.utc)
    selector, package, routes = signed_inputs()
    complete, jobs = cached_jobs(value, routes)
    observed_at = utc_time(value.get("observed_at"))
    age = (begin - observed_at).total_seconds()
    selection = parse_canonical(selector)
    if value.get("release_digest") != selection["digest"] or not 0 <= age <= 60:
        complete = False
    units_before = unit_slots()
    active, reads = ledger_snapshot(STATE / "fleet.sqlite", package, jobs)
    units_after, units_evidence = unit_slots()
    if units_before != (units_after, units_evidence):
        complete = False
    slots = reconcile_slots(active, units_after)
    for number, row in jobs.items():
        add_local_facts(row, reads.get(number, []), units_after)
    require(
        read_owned(SELECTOR, owner=0) == selector
        and hashlib.sha256(read_owned(ROUTES, owner=STATE.stat().st_uid)).hexdigest()
        == package["routes"],
        "active signed selection changed during sample",
    )
    elapsed = (datetime.now(timezone.utc) - begin).total_seconds()
    return {
        "schema_version": 1,
        "observed_at": utc_string(observed_at),
        "sources_complete": complete and 0 <= elapsed <= 15,
        "slots": slots,
        "jobs": list(jobs.values()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "cache", type=Path, help="already-acquired read-only GitHub cache"
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        if args.output and (
            args.output.resolve() == args.cache.resolve()
            or args.output.name != "queue-snapshot-v1.json"
        ):
            raise SnapshotError("choose a separate queue-snapshot-v1.json output")
        result = snapshot(
            collect(load_observation(args.cache)), now=datetime.now(timezone.utc)
        )
        data = json.dumps(result, separators=(",", ":")) + "\n"
        if args.output:
            atomic_export(args.output, data)
        else:
            sys.stdout.write(data)
    except SnapshotError as exc:
        print(f"shadow collection unavailable: {exc}", file=sys.stderr)
        return 2
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        ImportError,
        RecursionError,
        subprocess.SubprocessError,
        sqlite3.Error,
    ):
        print(
            "shadow collection unavailable: source could not be verified",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
