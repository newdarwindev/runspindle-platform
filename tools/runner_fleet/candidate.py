"""Bounded candidate queue observation; no exact-run isolation or rollout claim."""

import argparse
import hashlib
import json
import os
import re
import signal
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import FrameType
from typing import Any, Callable, ContextManager, Iterator, cast
from urllib.parse import quote

from . import manager as _manager
from . import model as _model
from . import state as _state
from .backend import ROOT, Backend, digest, execute, helper, image_binding
from .identity import binding
from .manager import Manager, require_runner_claim, runner_claims
from .memory import profile
from .model import ROOT as SOURCE

# Existing fleet APIs exchange dynamic JSON records. New campaign boundaries
# remain typed without pretending those legacy adapters have static schemas.
State: Any = _state.State
config: Any = _model.config
gh: Any = _manager.gh
pages: Any = _manager.pages
trusted: Any = _manager.trusted


def emit_campaign_marker(kind: str, payload: dict[str, Any]) -> None:
    """Best-effort nonsecret identity marker for an operator-retained process log."""
    try:
        print("RUNSPINDLE_CANDIDATE_EVENT " + json.dumps(
            {"kind": kind, "pid": os.getpid(), **payload},
            sort_keys=True, separators=(",", ":")
        ), file=sys.stderr, flush=True)
    except OSError:
        # A broken log stream must never strand admitted work before cleanup.
        pass


def process_start_ticks(pid: int) -> int:
    """Linux process birth identity, so a reused PID cannot control a campaign."""
    stat = Path(f"/proc/{pid}/stat").read_text()
    return int(stat.rsplit(") ", 1)[1].split()[19])


def settle_campaign_checkpoint(
    state: Any, checkpoint: dict[str, Any], phase: str, receipt_path: Path,
    *, recovery_started_unix: float | None = None,
) -> dict[str, Any]:
    """Atomically retain the final checkpoint and a per-campaign audit event."""
    if phase not in ("closed", "needs_recovery"):
        raise ValueError("Invalid candidate checkpoint phase")
    settled = checkpoint | {"phase": phase, "receipt_sha256": digest(receipt_path)}
    if recovery_started_unix is not None:
        settled["recovery_started_unix"] = recovery_started_unix
    with state.transaction():
        row = state.db.execute(
            "SELECT value FROM control WHERE key='candidate_campaign_checkpoint'"
        ).fetchone()
        current = json.loads(row[0]) if row else None
        if (not isinstance(current, dict)
                or current.get("campaign_id") != checkpoint.get("campaign_id")
                or current.get("phase") != "cleaning"):
            raise RuntimeError("Candidate checkpoint changed before settlement")
        state.db.execute("INSERT OR REPLACE INTO control VALUES(?,?)", (
            "candidate_campaign_checkpoint", json.dumps(settled),
        ))
        state._event(None, "candidate_checkpoint_settled", {
            "campaign_id": checkpoint["campaign_id"], "checkpoint": settled,
        })
    return settled


def validate_plan(p: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    fields = {
        "repositories",
        "acknowledge_repository_queue",
        "admission_seconds",
        "cleanup_seconds",
        "image_path",
        "image_sha256",
        "image_source_sha",
        "controller_sha256",
        "recipe_sha256",
        "tool_closure_sha256",
        "execution_source_sha",
        "execution_controller_sha256",
    }
    if not isinstance(p, dict) or set(p) != fields:
        raise ValueError("Unexpected or missing plan fields")
    expected = [cfg["owner"] + "/" + r for r in cfg["repositories"]]
    if p["repositories"] != expected or p["acknowledge_repository_queue"] is not True:
        raise ValueError(
            "Explicit configured-repository queue scope acknowledgment required"
        )
    if cfg["hosts"]["strix"]["capacity"] != 2 or cfg["job_timeout_seconds"] != 900:
        raise ValueError("Existing two-slot/15-minute policy changed")
    for key, limit in (("admission_seconds", 1200), ("cleanup_seconds", 300)):
        if type(p[key]) is not int or not 1 <= p[key] <= limit:
            raise ValueError("Invalid bounded duration")
    for key in (
        "image_sha256",
        "controller_sha256",
        "recipe_sha256",
        "tool_closure_sha256",
        "image_source_sha",
        "execution_source_sha",
        "execution_controller_sha256",
    ):
        width = 40 if key in ("image_source_sha", "execution_source_sha") else 64
        if not isinstance(p[key], str) or not re.fullmatch(
            r"[0-9a-f]{%d}" % width, p[key]
        ):
            raise ValueError("Invalid exact candidate binding")
    image = Path(p["image_path"])
    if image.parent != ROOT / "images" or not re.fullmatch(
        r"candidate-[0-9a-f]{12}\.qcow2", image.name
    ):
        raise ValueError("Only a sealed candidate path is allowed")
    return p


def verify_image(p: dict[str, Any], directory: str | Path) -> None:
    image = Path(p["image_path"])
    if image.is_symlink() or not image.is_file():
        raise ValueError("Candidate missing or symlinked")
    stat = image.stat()
    if stat.st_uid != 0 or stat.st_mode & 0o222:
        raise ValueError("Candidate must be root-owned and read-only")
    sha = digest(image)
    if sha != p["image_sha256"]:
        raise ValueError("Wrong image digest")
    manifest = Path(directory) / ("candidate-" + p["image_source_sha"] + ".json")
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError("Exact candidate manifest unavailable")
    bound = image_binding(
        image, manifest, sha, candidate=True
    )
    if any(
        bound[k] != p[k]
        for k in (
            "image_source_sha",
            "controller_sha256",
            "recipe_sha256",
            "tool_closure_sha256",
        )
    ):
        raise ValueError("Wrong candidate source binding")


def verify_executor(plan: dict[str, Any]) -> dict[str, str]:
    revision = execute(["git", "-C", str(SOURCE), "rev-parse", "HEAD"]).stdout.strip()
    dirty = execute(
        ["git", "-C", str(SOURCE), "status", "--porcelain", "--untracked-files=all"]
    ).stdout.strip()
    controller = binding(SOURCE)["controller_sha256"]
    if (
        dirty
        or revision != plan["execution_source_sha"]
        or controller != plan["execution_controller_sha256"]
    ):
        raise ValueError("Execution controller differs from reviewed clean source")
    return {"source_sha": revision, "controller_sha256": controller}


class CampaignDeadline(BaseException):
    """Bypasses broad operational Exception handlers; capacity remains occupied."""


@contextmanager
def time_budget(seconds: float) -> Iterator[None]:
    if signal.getitimer(signal.ITIMER_REAL) != (0.0, 0.0):
        raise RuntimeError("Existing process timer; refusing to replace it")
    previous = signal.getsignal(signal.SIGALRM)

    def expired(signum: int, frame: FrameType | None) -> None:
        raise CampaignDeadline("Campaign phase deadline")

    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def protected_images() -> dict[str, str]:
    """Never write these files; verify both pairs before/after the campaign."""
    return {
        name: digest(ROOT / "images" / name)
        for name in (
            "qualified.qcow2",
            "qualified.json",
            "qualified.previous.qcow2",
            "qualified.previous.json",
        )
    }


def idle_host(manager: "QueueManager") -> dict[str, str]:
    service = execute(
        [
            "systemctl",
            "show",
            "runspindle-fleet.service",
            "--property=ActiveState,SubState,UnitFileState",
        ],
        check=True,
    )
    fields = dict(
        line.split("=", 1) for line in service.stdout.splitlines() if "=" in line
    )
    if fields.get("ActiveState") != "inactive":
        raise RuntimeError("Existing manager must already be stopped")
    if (
        manager.state.get("drained") is not True
        or manager.state.active()
        or manager.state.get("error")
    ):
        raise RuntimeError("Shared state must be explicitly drained and idle")
    for slot in range(2):
        guest = helper("observe", slot)
        if (
            guest.get("ActiveState") not in ("inactive", "failed")
            or int(guest.get("MainPID", -1)) != 0
        ):
            raise RuntimeError("Guest ownership or termination not verified")
        if any((ROOT / "slots" / str(slot)).iterdir()):
            raise RuntimeError("Existing slot files require reconciliation")
    for repo in manager.cfg["repositories"]:
        if any(
            r["name"].startswith("runspindle-fleet-")
            for r in cast(Callable[..., list[dict[str, Any]]], manager.registrations)(
                repo
            )
        ):
            raise RuntimeError("Existing fleet registrations require reconciliation")
    return fields


class CandidateBackend(Backend):
    def __init__(
        self, state: Any, plan: dict[str, Any], campaign_id: str,
        cleanup_hold_seconds: int = 0,
    ) -> None:
        cast(Callable[..., None], super().__init__)(
            state, Path(plan["image_path"]), discard_ci_guest_disk=True
        )
        self.plan, self.campaign_id = plan, campaign_id
        self.cleanup_hold_seconds = cleanup_hold_seconds
        self.cleanup_hold_used = False

    def create(self, resource: dict[str, Any], prepare: bool = False) -> None:
        if prepare:
            raise ValueError("Candidate backend cannot prepare an image")
        verify_executor(self.plan)
        verify_image(self.plan, self.state.directory)
        cast(Callable[..., None], super().create)(resource)

    def destroy(self, resource: dict[str, Any]) -> None:
        """Retain a durable boundary after verified guest destruction."""
        cast(Callable[..., None], super().destroy)(resource)
        slot = resource["slot"]
        observed = helper("observe", slot)
        if (observed.get("slot") != slot or observed.get("resource_id") is not None
                or observed.get("ActiveState") != "inactive"
                or int(observed.get("MainPID", -1)) != 0
                or any((ROOT / "slots" / str(slot)).iterdir())):
            raise RuntimeError("Candidate guest destruction readback unavailable")
        record_cleanup_effect(self.state, resource, "candidate_guest_destroyed", {
            "slot": slot, "runner_id": resource["details"].get("runner_id"),
            "runner_name": resource["runner_name"], "observed_guest": observed,
            "slot_empty": True,
        })
        current = [row for row in self.state.active() if row["id"] == resource["id"]]
        details = current[0]["details"] if len(current) == 1 else {}
        claim = details.get("claimed_job", {})
        if (self.cleanup_hold_seconds and not self.cleanup_hold_used
                and details.get("cleanup_reason") == "job success"
                and details.get("operational_status") == "passed"
                and claim.get("status") == "completed"
                and claim.get("conclusion") == "success"
                and type(details.get("runner_id")) is int):
            self.cleanup_hold_used = True
            with self.state.transaction():
                self.state._event(resource["id"], "candidate_cleanup_hold_started", {
                    "campaign_id": self.campaign_id,
                    "seconds": self.cleanup_hold_seconds,
                    "stage": "candidate_guest_destroyed",
                })
            time.sleep(self.cleanup_hold_seconds)


def record_cleanup_effect(
    state: Any, resource: dict[str, Any], kind: str, evidence: dict[str, Any],
) -> None:
    """Atomically pin one ordered candidate teardown effect to its reservation."""
    if kind not in ("candidate_guest_destroyed", "candidate_runner_removed"):
        raise ValueError("Unsupported candidate cleanup effect")
    with state.transaction():
        row = state.db.execute(
            "SELECT phase,details FROM resources WHERE id=?", (resource["id"],)
        ).fetchone()
        details = json.loads(row["details"]) if row else None
        previous = details.get("candidate_cleanup_stage") if isinstance(details, dict) else None
        expected = None if kind == "candidate_guest_destroyed" else "candidate_guest_destroyed"
        if (row is None or row["phase"] != "cleaning"
                or details.get("candidate_campaign") != resource["details"].get("candidate_campaign")
                or previous != expected):
            raise RuntimeError("Candidate cleanup phase changed")
        details["candidate_cleanup_stage"] = kind
        details.setdefault("candidate_cleanup_effects", {})[kind] = evidence
        state.db.execute("UPDATE resources SET details=?,updated=? WHERE id=?", (
            json.dumps(details), time.time(), resource["id"],
        ))
        state._event(resource["id"], kind, evidence)


class QueueManager(Manager):
    """Preserve provisioning trust; observe broader actual server assignment."""

    backend: CandidateBackend
    state: Any
    arm_deadline: Callable[[], None]

    def __init__(
        self,
        cfg: dict[str, Any],
        directory: str | Path,
        backend: CandidateBackend,
        admission_end: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        cast(Callable[..., None], super().__init__)(cfg, directory, backend)
        self.admission_end, self.clock = admission_end, clock
        self.assignment_watch: dict[str, set[tuple[int, int]]] = {
            repo: set() for repo in cfg["repositories"]
        }
        self._last_selection_snapshot: str | None = None
        self._last_paused_snapshot: str | None = None
        self.cross_guest_attempts = 0
        self.cross_guest_verified = False
        self.cross_guest_error: str | None = None
        self.arm_deadline = lambda: None

    def probe_peers(self) -> None:
        """Optional live peer denial evidence; never changes campaign outcome."""
        if self.cross_guest_verified or self.cross_guest_attempts >= 3:
            return
        resources = sorted(
            (r for r in self.state.active()
             if r["details"].get("candidate_campaign") == self.backend.campaign_id
             and r["phase"] == "running"),
            key=lambda r: r["slot"],
        )
        if len(resources) != 2 or [r["slot"] for r in resources] != [0, 1]:
            return
        self.cross_guest_attempts += 1
        try:
            observed = [helper("observe", r["slot"]) for r in resources]
            if any(host.get("resource_id") != resource["id"]
                   or host.get("ActiveState") != "active"
                   or int(host.get("MainPID", 0)) <= 0
                   for host, resource in zip(observed, resources)):
                raise RuntimeError("Both owned guest processes not active")
            for resource in resources:
                self.backend.ssh(resource, "true\n", timeout=8)
            proofs = []
            for resource, peer in ((resources[0], resources[1]), (resources[1], resources[0])):
                address = f"10.231.{peer['slot']}.2"
                script = """python3 - <<'GUEST'
import json, socket
address = 'PEER'
try:
    with socket.create_connection((address, 22), timeout=2):
        denied = False
except OSError:
    denied = True
print(json.dumps({'peer_address': address, 'peer_port': 22, 'peer_denied': denied}))
raise SystemExit(0 if denied else 2)
GUEST
""".replace("PEER", address)
                result = self.backend.ssh(resource, script, timeout=8, check=False)
                proof = json.loads(result.stdout)
                if (result.returncode != 0 or proof != {
                    "peer_address": address, "peer_port": 22, "peer_denied": True,
                }):
                    raise RuntimeError("Live peer denial probe failed")
                proofs.append(proof)
            at = time.time()
            for resource, peer, host, proof in zip(resources, reversed(resources), observed, proofs):
                self.state.update(resource, "running", cross_guest_probe={
                    "at": at, "resource_id": resource["id"], "slot": resource["slot"],
                    "peer_resource_id": peer["id"], "peer_slot": peer["slot"],
                    "host_active": host["ActiveState"] == "active",
                    "host_main_pid": int(host["MainPID"]),
                    "host_peer_ssh_reachable": True, **proof,
                })
            self.cross_guest_verified = True
        except Exception as error:
            self.cross_guest_error = type(error).__name__

    def reserve_job(
        self, job: dict[str, Any], memory_profile: str | None = None
    ) -> dict[str, Any]:
        return cast(
            dict[str, Any],
            self.state.reserve(
                job,
                details={
                    "candidate_campaign": self.backend.campaign_id,
                    "candidate_sha256": self.backend.plan["image_sha256"],
                    "memory_profile": memory_profile or profile(job),
                },
                candidate_campaign_id=self.backend.campaign_id,
            ),
        )

    def tick(self, poll: bool = True) -> None:
        control_before = self.state.get("candidate_drain_control")
        try:
            super().tick(poll=poll)
        except _state.CandidateAdmissionPaused:
            # A concurrent pause won the SQLite writer transaction. Existing
            # resources were advanced; the next tick observes the pause.
            self.state.set("heartbeat", time.time())
        control_after = self.state.get("candidate_drain_control")
        if (not poll or control_before != control_after or not isinstance(control_after, dict)
                or control_after.get("campaign_id") != self.backend.campaign_id
                or control_after.get("paused") is not True
                or type(control_after.get("transition_event_id")) is not int
                or self.state.active()):
            return
        queue = self.state.get("queue", [])
        if not isinstance(queue, list) or not 1 <= len(queue) <= 100:
            return
        fields = ("repository", "id", "run_id", "run_attempt", "head_sha",
                  "head_repository", "head_branch", "event", "workflow_path",
                  "name", "labels", "created_at", "status", "runner_id",
                  "runner_name")
        snapshot = {
            "campaign_id": self.backend.campaign_id,
            "image_sha256": self.backend.plan["image_sha256"],
            "pause_event_id": control_after["transition_event_id"],
            "queue": [{key: job.get(key) for key in fields} for job in queue],
            "active_resource_ids": [],
        }
        encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
        if encoded == self._last_paused_snapshot:
            return
        with self.state.transaction():
            current = self.state.get("candidate_drain_control")
            if current == control_after and not self.state.active():
                self.state._event(None, "candidate_paused_queue_observed", snapshot)
                self._last_paused_snapshot = encoded

    def remove_registration(self, resource: dict[str, Any]) -> None:
        """Pin verified runner removal after the guest-destroyed boundary."""
        cast(Callable[..., None], super().remove_registration)(resource)
        runner_id = resource["details"].get("runner_id")
        runner_name = resource["runner_name"]
        inventory = self.registrations(resource["repository"])
        if ((runner_id is not None and (type(runner_id) is not int or runner_id <= 0))
                or not isinstance(inventory, list)
                or any(type(row.get("id")) is not int or not isinstance(row.get("name"), str)
                       for row in inventory)
                or any((runner_id is not None and row["id"] == runner_id)
                       or row["name"] == runner_name for row in inventory)):
            raise RuntimeError("Candidate runner removal readback unavailable")
        record_cleanup_effect(self.state, resource, "candidate_runner_removed", {
            "repository": resource["repository"], "runner_id": runner_id,
            "runner_name": runner_name, "registration_absent": True,
        })

    def memory_available(self, candidate: str, active: list[dict[str, Any]]) -> bool:
        return super().memory_available(candidate, active)

    def can_admit(self) -> bool:
        hold = getattr(self.backend, "cleanup_hold_seconds", 0)
        hold_enabled = type(hold) is int and hold > 0
        control = self.state.get("candidate_drain_control")
        limit = control.get("max_reservations") if isinstance(control, dict) else None
        made = control.get("reservations_made", 0) if isinstance(control, dict) else -1
        return (
            not self.stopping
            and isinstance(control, dict)
            and control.get("campaign_id") == self.backend.campaign_id
            and control.get("paused") is False
            and type(made) is int and made >= 0
            and (limit is None or (type(limit) is int and limit == 1 and made < limit))
            and self.clock() < self.admission_end
            and not self.state.get("error")
            and not (hold_enabled and (getattr(self.backend, "cleanup_hold_used", False) is True
                                      or bool(self.state.active())))
            and not any(
                r["phase"] in ("uncertain", "cleaning") for r in self.state.active()
            )
        )

    def select_jobs(self, queue, active, cursor, drained):
        """Admit the candidate-specific public workflow on trusted main only."""
        selected, next_cursor = _model.choose_jobs(
            self.cfg, "strix", queue, active, cursor, drained,
            candidate_video_workflow=True,
        )
        if selected and len(queue) <= 100 and len({job["repository"] for job in queue}) >= 2:
            # A policy proposal is not a reservation: the later memory gate may
            # decline it. Keep the competing queue/cursor for a live fairness
            # reviewer to compare with actual durable reservation events.
            def identity(job: dict[str, Any]) -> dict[str, Any]:
                return {key: job.get(key) for key in
                        ("repository", "id", "run_id", "run_attempt", "head_sha",
                         "head_repository", "head_branch", "event", "workflow_path",
                         "name", "labels", "created_at")}

            snapshot = {
                "campaign_id": self.backend.campaign_id,
                "image_sha256": self.backend.plan["image_sha256"],
                "queue": [identity(job) for job in queue],
                "active": [resource["id"] for resource in active],
                "cursor_before": cursor,
                "selected": [identity(job) for job in selected],
                "cursor_after_policy": next_cursor,
                "reservation": "not_claimed",
            }
            encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
            if encoded != self._last_selection_snapshot:
                with self.state.transaction():
                    self.state._event(None, "candidate_selection", snapshot)
                self._last_selection_snapshot = encoded
        return selected, next_cursor

    def inventory(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        # Inventory all eligible-server observations, including untrusted runs,
        # so actual claims cannot silently inherit a selected job's identity.
        queue, jobs = [], []
        for repo in self.cfg["repositories"]:
            full = self.cfg["owner"] + "/" + repo
            runs = {}
            for status in ("queued", "in_progress"):
                for run in pages(
                    "repos/" + full + "/actions/runs?status=" + status, "workflow_runs"
                ):
                    runs[(run["id"], run["run_attempt"])] = run
            active = [r for r in self.state.active() if r["repository"] == repo]
            if active:
                since = datetime.fromtimestamp(
                    min(r["created"] for r in active) - 60, timezone.utc
                ).strftime("%Y-%m-%dT%H:%M:%SZ")
                for run in pages(
                    "repos/"
                    + full
                    + "/actions/runs?created="
                    + quote(">" + since, safe=""),
                    "workflow_runs",
                ):
                    runs[(run["id"], run["run_attempt"])] = run
            watched = set(self.assignment_watch[repo])
            for resource in active:
                claim = resource["details"].get("claimed_job", {})
                if claim.get("run_id") and claim.get("run_attempt"):
                    watched.add((claim["run_id"], claim["run_attempt"]))
            for identity, attempt in watched - set(runs):
                run = gh(
                    "repos/"
                    + full
                    + "/actions/runs/"
                    + str(identity)
                    + "/attempts/"
                    + str(attempt)
                )
                if run.get("id") != identity or run.get("run_attempt") != attempt:
                    raise RuntimeError("Watched run attempt cannot be resolved")
                runs[(identity, attempt)] = run
            self.assignment_watch[repo] = {
                (r["id"], r["run_attempt"])
                for r in runs.values()
                if r["status"] != "completed"
            }
            for run in runs.values():
                for job in pages(
                    "repos/"
                    + full
                    + "/actions/runs/"
                    + str(run["id"])
                    + "/attempts/"
                    + str(run["run_attempt"])
                    + "/jobs",
                    "jobs",
                ):
                    observed = job | {
                        "repository": repo,
                        "run_id": run["id"],
                        "run_attempt": run["run_attempt"],
                        "head_sha": run["head_sha"],
                        "event": run["event"],
                        "head_branch": run["head_branch"],
                        "head_repository": run.get("head_repository", {}).get("full_name"),
                        "workflow_path": run.get("path"),
                        "source_trusted": trusted(run, full),
                    }
                    jobs.append(observed)
                    if observed["status"] == "queued" and observed["source_trusted"]:
                        queue.append(observed)
        queue.sort(key=lambda j: (j.get("created_at", ""), j["id"]))
        return queue, jobs

    def cancel_claim(self, resource: dict[str, Any], job: dict[str, Any]) -> bool:
        require_runner_claim(resource, job)
        # GitHub offers run-scoped cancellation, not atomic attempt-scoped
        # cancellation. Never risk cancelling a successor rerun via this API.
        run = gh(
            "repos/"
            + self.cfg["owner"]
            + "/"
            + resource["repository"]
            + "/actions/runs/"
            + str(job["run_id"])
        )
        exact = (
            run.get("id") == job["run_id"]
            and run.get("head_sha") == job["head_sha"]
            and run.get("run_attempt") == job["run_attempt"]
        )
        self.state.update(
            resource,
            resource["phase"],
            remote_cancellation="not_requested_guest_cleanup_only",
            cancellation_identity_verified=exact,
        )
        if not exact:
            raise RuntimeError("Claimed run attempt changed; no remote cancellation")
        return False

    def advance(self, resource: dict[str, Any], jobs: list[dict[str, Any]]) -> None:
        if resource["phase"] == "starting" and not resource["details"].get(
            "candidate_job_deadline"
        ):
            # Conservative: starts before registration/isolation, not after a job
            # starts. The independent alarm can end the campaign early, never late.
            self.state.update(
                resource, "starting", candidate_job_deadline=time.time() + 900
            )
        self.arm_deadline()
        try:
            claims = runner_claims(resource, jobs)
        except RuntimeError as error:
            self.state.update(resource, "uncertain", error=str(error))
            self.stopping = True
            return
        if len(claims) > 1:
            self.state.update(resource, "uncertain", error="Multiple server claims")
            self.stopping = True
            return
        if claims:
            # This is attribution after assignment, NOT a pre-execution gate.
            self.state.update(resource, resource["phase"], claimed_job=claims[0])
            if not claims[0].get("source_trusted"):
                self.state.update(
                    resource, "uncertain", error="Untrusted server assignment"
                )
                self.stopping = True
                return
        cast(Callable[..., None], super().advance)(resource, jobs)
        self.arm_deadline()


def cleanup_campaign(manager: QueueManager, campaign_id: str) -> None:
    """Only own reservations; stop and deregister independently on any failure."""
    for resource in manager.state.active():
        if resource["details"].get("candidate_campaign") != campaign_id:
            continue  # Never touch foreign resources; final idle verification stays blocked.
        manager.state.update(resource, "cleaning")
        errors = []
        claimed = resource["details"].get("claimed_job", {})
        if claimed and claimed.get("status") != "completed":
            try:
                manager.cancel_claim(resource, claimed)
            except Exception:
                errors.append("claimed run identity unresolved; no remote cancellation")
        try:
            cast(Callable[..., None], manager.backend.destroy)(resource)
        except Exception:
            errors.append("guest termination or files uncertain")
        try:
            cast(Callable[..., None], manager.remove_registration)(resource)
        except Exception:
            errors.append("runner deregistration uncertain")
        if errors:
            manager.state.update(resource, "uncertain", error="; ".join(errors))
        else:
            manager.state.update(
                resource,
                "destroyed",
                cleanup_verified=True,
                operational_status="blocked",
            )


def receipts(state: Any, campaign_id: str) -> list[dict[str, Any]]:
    def isolation_artifact(identity: str) -> dict[str, str] | None:
        path = state.directory / "resources" / identity / "isolation.json"
        try:
            return ({"path": str(path), "sha256": digest(path)}
                    if not path.is_symlink() and path.is_file() else None)
        except OSError:
            return None

    rows = []
    for raw in state.db.execute("SELECT * FROM resources ORDER BY created"):
        row = dict(raw)
        details = json.loads(row["details"])
        if details.get("candidate_campaign") != campaign_id:
            continue
        claimed = details.get("claimed_job", {})
        job_log = state.directory / "resources" / row["id"] / "github-job.log"
        log_evidence = (
            {"path": str(job_log), "sha256": digest(job_log), "size": job_log.stat().st_size}
            if not job_log.is_symlink() and job_log.is_file()
            else None
        )
        rows.append(
            {
                "resource_id": row["id"],
                "repository": row["repository"],
                "requested_job": row["requested_job"],
                "phase": row["phase"],
                "candidate_sha256": details.get("candidate_sha256"),
                "cleanup_verified": details.get("cleanup_verified", False),
                "registered_runner_id": details.get("runner_id"),
                "registered_runner_name": row["runner_name"],
                "runner_binding_matches": (
                    type(details.get("runner_id")) is int
                    and details["runner_id"] > 0
                    and claimed.get("runner_id") == details["runner_id"]
                    and claimed.get("runner_name") == row["runner_name"]
                ),
                "isolation": details.get("isolation"),
                "isolation_log": isolation_artifact(row["id"]),
                "cross_guest_probe": details.get("cross_guest_probe"),
                "observed_guest": details.get("observed_guest"),
                "actual_claim": {
                    k: claimed.get(k)
                    for k in (
                        "id",
                        "run_id",
                        "run_attempt",
                        "head_sha",
                        "workflow_path",
                        "event",
                        "head_branch",
                        "source_trusted",
                        "conclusion",
                        "runner_id",
                        "runner_name",
                        "labels",
                        "name",
                        "status",
                        "started_at",
                        "completed_at",
                        "created_at",
                        "html_url",
                    )
                },
                "job_steps": [
                    {k: step.get(k) for k in ("name", "status", "conclusion")}
                    for step in (claimed.get("steps") or [])
                    if isinstance(step, dict)
                ],
                "github_job_log": log_evidence,
                "github_job_log_error": details.get("log_error"),
                "operational_status": details.get("operational_status", "blocked"),
                "cleanup_reason": details.get("cleanup_reason"),
                "cancellation_identity_verified": details.get(
                    "cancellation_identity_verified"
                ),
                "remote_cancellation": details.get(
                    "remote_cancellation", "not_requested"
                ),
            }
        )
    return rows


def run_campaign(
    plan: dict[str, Any],
    directory: str | Path,
    acknowledge: bool,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    budget: Callable[[float], ContextManager[None]] = time_budget,
    *, cleanup_hold_seconds: int = 0, max_reservations: int | None = None,
) -> dict[str, Any]:
    if acknowledge is not True:
        raise ValueError(
            "Explicit execution acknowledgment of repository-wide assignment required"
        )
    cfg = config()
    validate_plan(plan, cfg)
    if type(cleanup_hold_seconds) is not int or not 0 <= cleanup_hold_seconds <= 90:
        raise ValueError("Invalid bounded cleanup fault hold")
    if max_reservations is not None and (type(max_reservations) is not int or max_reservations != 1):
        raise ValueError("Only one-reservation trial cap is supported")
    if cleanup_hold_seconds and max_reservations is not None:
        raise ValueError("Cleanup interruption and single-reservation trial are distinct")
    verify_image(plan, directory)
    execution_identity = verify_executor(plan)
    campaign_id = uuid.uuid4().hex
    state = State(directory)
    manager = QueueManager(
        cfg,
        directory,
        CandidateBackend(state, plan, campaign_id, cleanup_hold_seconds),
        clock() + plan["admission_seconds"],
        clock,
    )
    originals = {}
    reason, before_service = "completed", None
    old_handlers = {}
    try:
        with state.lock():
            previous = state.get("candidate_campaign_checkpoint")
            if previous is not None:
                if (not isinstance(previous, dict)
                        or previous.get("schema_version") != 1
                        or previous.get("phase") != "closed"
                        or not isinstance(previous.get("campaign_id"), str)
                        or not re.fullmatch(r"[0-9a-f]{32}", previous["campaign_id"])
                        or not isinstance(previous.get("receipt_sha256"), str)
                        or not re.fullmatch(r"[0-9a-f]{64}", previous["receipt_sha256"])):
                    raise RuntimeError("Prior candidate campaign requires recovery")
                old_receipt = state.directory / ("candidate-queue-" + previous["campaign_id"] + ".json")
                if (old_receipt.is_symlink() or not old_receipt.is_file()
                        or digest(old_receipt) != previous["receipt_sha256"]):
                    raise RuntimeError("Prior candidate receipt missing or changed")
            with budget(300):
                before_service = idle_host(manager)
                originals = protected_images()
                verify_image(plan, directory)
            checkpoint = {
                "schema_version": 1,
                "campaign_id": campaign_id,
                "phase": "active",
                "plan_sha256": hashlib.sha256(json.dumps(
                    plan, sort_keys=True, separators=(",", ":")
                ).encode()).hexdigest(),
                "execution_controller": execution_identity,
                "image_sha256": plan["image_sha256"],
                "protected_images": originals,
                "service_before": before_service,
                "started_unix": time.time(),
                "manager_pid": os.getpid(),
                "manager_start_ticks": process_start_ticks(os.getpid()),
                "admission_deadline_unix": time.time() + plan["admission_seconds"],
                "max_reservations": max_reservations,
            }
            state.set("candidate_campaign_checkpoint", checkpoint)
            state.set("candidate_drain_control", {
                "campaign_id": campaign_id, "paused": False,
                "max_reservations": max_reservations,
                "reservations_made": 0,
                "changed_unix": time.time(),
            })
            emit_campaign_marker("start", {
                "campaign_id": campaign_id,
                "plan_sha256": checkpoint["plan_sha256"],
                "started_unix": checkpoint["started_unix"],
            })
            # The durable drained flag is NEVER cleared by this foreground command.
            manager.admission_end = clock() + plan["admission_seconds"]
            for sig in (signal.SIGTERM, signal.SIGINT):
                old_handlers[sig] = signal.getsignal(sig)
                signal.signal(sig, lambda *args: setattr(manager, "stopping", True))
            try:
                with budget(plan["admission_seconds"] + 900):
                    execution_end = clock() + plan["admission_seconds"] + 900

                    def arm() -> None:
                        limit = execution_end
                        for r in state.active():
                            wall_deadline = r["details"].get("candidate_job_deadline")
                            if wall_deadline:
                                limit = min(
                                    limit, clock() + max(0, wall_deadline - time.time())
                                )
                        signal.setitimer(
                            signal.ITIMER_REAL, max(0.001, limit - clock())
                        )

                    manager.arm_deadline = (
                        arm if budget is time_budget else lambda: None
                    )
                    while not manager.stopping:
                        manager.arm_deadline()
                        cast(Callable[[], None], manager.tick)()
                        manager.probe_peers()
                        if manager.state.get("error") or any(
                            r["phase"] == "uncertain" for r in state.active()
                        ):
                            reason = "uncertain_lifecycle"
                            break
                        if clock() >= manager.admission_end and not state.active():
                            break
                        if (max_reservations is not None
                                and state.get("candidate_drain_control", {}).get("reservations_made") == max_reservations
                                and not state.active()):
                            break
                        if cleanup_hold_seconds and manager.backend.cleanup_hold_used and not state.active():
                            break
                        sleep(min(cfg["poll_seconds"], 2))
                    if manager.stopping:
                        reason = "cancelled_or_assignment_failure"
            except CampaignDeadline:
                reason = "execution_deadline"
            except Exception:
                reason = "operational_error"
            finally:
                manager.stopping = True
                try:
                    state.set("candidate_campaign_checkpoint", checkpoint | {"phase": "cleaning"})
                except Exception:
                    reason = "cleanup_uncertain"
                try:
                    with budget(plan["cleanup_seconds"]):
                        cleanup_campaign(manager, campaign_id)
                except (CampaignDeadline, Exception):
                    reason = "cleanup_uncertain"
                    for r in state.active():
                        if r["details"].get("candidate_campaign") == campaign_id:
                            state.update(
                                r,
                                "uncertain",
                                error="Campaign cleanup deadline or failure",
                            )
            # Read-only restoration verification. Operator retains control of restart/resume.
            with budget(300):
                execution_unchanged = verify_executor(plan) == execution_identity
                unchanged = protected_images() == originals
                after = execute(
                    [
                        "systemctl",
                        "show",
                        "runspindle-fleet.service",
                        "--property=ActiveState,SubState,UnitFileState",
                    ],
                    check=True,
                )
                fields = dict(
                    line.split("=", 1)
                    for line in after.stdout.splitlines()
                    if "=" in line
                )
                service_unchanged = fields == before_service
            records = receipts(state, campaign_id)
            clean = (
                not state.active()
                and unchanged
                and service_unchanged
                and execution_unchanged
            )
            observed = bool(records) and all(
                r["cleanup_verified"]
                and r["phase"] == "destroyed"
                and r["operational_status"] == "passed"
                and r["actual_claim"].get("conclusion") == "success"
                and r["actual_claim"].get("source_trusted") is True
                for r in records
            )
            report = {
                "status": "passed"
                if clean and observed and reason == "completed"
                else "blocked",
                "reason": reason,
                "evidence_class": "bounded_candidate_queue_observation",
                "campaign_id": campaign_id,
                "plan_sha256": checkpoint["plan_sha256"],
                "checkpoint_started_unix": checkpoint["started_unix"],
                "execution_controller": execution_identity,
                "image_preparation": {
                    k: plan[k]
                    for k in (
                        "image_source_sha",
                        "controller_sha256",
                        "recipe_sha256",
                        "tool_closure_sha256",
                    )
                },
                "assignment_scope": "repository_queue_not_exact_run",
                "qualified_and_rollback_unchanged": unchanged,
                "service_unchanged": service_unchanged,
                "drained": state.get("drained"),
                "max_reservations": max_reservations,
                "ready_for_operator_restore": clean,
                "receipts": records,
                "cross_guest_probe_attempts": manager.cross_guest_attempts,
                "cross_guest_probe_verified": manager.cross_guest_verified,
                "cross_guest_probe_error": manager.cross_guest_error,
                "rollout_qualification": "not_claimed",
            }
            output = state.directory / ("candidate-queue-" + campaign_id + ".json")
            descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "w") as stream:
                stream.write(json.dumps(report, indent=2))
                stream.flush()
                os.fsync(stream.fileno())
            directory_descriptor = os.open(state.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
            settle_campaign_checkpoint(
                state, checkpoint, "closed" if clean else "needs_recovery", output,
            )
            return report
    finally:
        for sig, previous in old_handlers.items():
            signal.signal(sig, previous)
        manager.state.db.close()
        state.db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument(
        "--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet"
    )
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--acknowledge-repository-queue", action="store_true")
    args = parser.parse_args()
    p = validate_plan(json.loads(args.plan.read_text()), config())
    if args.execute:
        print(
            "WARNING: THIS CAMPAIGN REGISTERS EPHEMERAL RUNNERS THAT CAN CLAIM "
            f"ANY MATCHING QUEUED JOB IN THE {len(p['repositories'])} CONFIGURED REPOSITORIES. IT MAY "
            "RUN JOBS OTHER THAN THE REQUESTED ONES AND LEAVES THE NORMAL FLEET "
            "STOPPED AND DRAINED AFTER CLEANUP.",
            file=sys.stderr,
        )
        report = run_campaign(p, args.state_dir, args.acknowledge_repository_queue)
        print(json.dumps(report))
        return 0 if report["status"] == "passed" else 2
    verify_image(p, args.state_dir)
    verify_executor(p)
    print(
        json.dumps(
            {
                "status": "plan_valid",
                "execution": "not_run",
                "assignment_scope": "repository_queue_not_exact_run",
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
