"""Source-only supervisor envelope for the single already-queued Core auth_2.

The installer pins this module before import and provides independent,
root-controlled approval hashes and the ordinary-service launcher entry
point. Nothing here installs, dispatches or automatically falls back.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct

SCOPE = {
    "repository": "newdarwindev/runspindle-core", "workflow_id": 417698608,
    "run_id": 48514187992, "attempt": 1, "job_id": 149039841933,
    "name": "validation / auth_2", "head_sha": "8fd353625fb7724ae0aadd4b6ff16a36b4b3c898",
    "head_branch": "ci/core-a5-shared-lock-qualification-20261210",
    "workflow_blob": "744358f5cf2653f7bb39d38323b9331271967e7d",
}
OPT = Path("/opt/runspindle-fleet")
EVIDENCE = OPT / "core-auth2-one-job"
# The corrected launcher must never replace the first installed wrapper or
# plan. Retain the same one-use lock and claim authority under EVIDENCE.
REVIEW = EVIDENCE / "review-2"
SUPERVISOR = REVIEW / "strix_core_one_job.py"
PLAN_PATH = REVIEW / "plan.json"
IMAGES = Path("/var/lib/runspindle-fleet/images")
V1_RECEIPT = "1370a0c2cb06b8f7457171eb627362c0f17cbe16ba6de0268e8d345ff6944792"
ARCHIVE_WIRE = EVIDENCE / "ordinary-sealed-archive-wire-20261210.py"
ARCHIVE_CHECKER = OPT / "tools/runner_fleet/ordinary_archive_receipt.py"
ARCHIVE_WIRE_SHA = "54b82fca4d8ef7832a715e51ebbec9e9626802f600b400ec5f82c5f6279cee0f"
ARCHIVE_CHECKER_SHA = "04c324416e087b1439ede79d4ab514f7587a0101d8cb51358e7de8fccbce218f"
V1_COPY = EVIDENCE / "v1-attested-strix_pilot.py"
EMPTY_PACKAGE = EVIDENCE / "worker/tools/strix_ordinary/__init__.py"
EMPTY_PACKAGE_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
V1_DISPATCHER_SHA = "00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c"
HEX = re.compile(r"[0-9a-f]{64}")


class Refused(ValueError):
    pass


def need(condition, problem):
    if not condition:
        raise Refused(problem)


def digest(value):
    return type(value) is str and HEX.fullmatch(value) is not None


def canon(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def root_path(path, *, owner=0, trust_root=Path("/")):
    """No symlink/group-write/default ACL along a trusted named path."""
    need(path.is_absolute() and path.resolve(strict=True) == path, "path alias")
    parents = [path, *path.parents]
    for parent in reversed(parents[:parents.index(trust_root) + 1]):
        info = parent.lstat()
        need(stat.S_ISDIR(info.st_mode) and info.st_uid == owner and not info.st_mode & 0o022,
             "uncontrolled directory")
        need(not {"system.posix_acl_access", "system.posix_acl_default"} & set(os.listxattr(parent)),
             "directory ACL differs")


def read_pin(path, expected, *, owner=0, trust_root=Path("/"), immutable=False):
    need(digest(expected) and path.is_absolute() and path.resolve(strict=True) == path, "invalid file pin")
    root_path(path.parent, owner=owner, trust_root=trust_root)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_uid == owner and info.st_nlink == 1
             and not info.st_mode & 0o022 and "system.posix_acl_access" not in os.listxattr(stream.fileno()),
             "uncontrolled file")
        if immutable:
            flags = struct.unpack("I", fcntl.ioctl(stream.fileno(), 0x80086601, struct.pack("I", 0)))[0]
            need(not info.st_mode & 0o222 and flags & 0x10, "missing immutable seal")
        payload = stream.read(4_194_305)
        empty_package = path == EMPTY_PACKAGE and expected == EMPTY_PACKAGE_SHA256
        need((bool(payload) or empty_package) and len(payload) <= 4_194_304
             and sha(payload) == expected, "file pin differs")
        fields = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        need(fields(info) == fields(os.fstat(stream.fileno())) == fields(path.lstat()), "file changed")
    return payload


def parse_plan(raw):
    plan = json.loads(raw)
    need(type(plan) is dict and raw == canon(plan) and set(plan) == {
        "version", "scope", "repository_id", "issuer_request_sha256",
        "activation_sha256", "selector_sha256", "image_sha256", "source_closure",
    }, "invalid approval fields")
    need(type(plan["version"]) is int and plan["version"] == 1
         and type(plan["repository_id"]) is int and plan["repository_id"] > 0
         and canon(plan["scope"]) == canon(SCOPE), "exact auth_2 scope changed")
    need(all(digest(plan[n]) for n in ("issuer_request_sha256", "activation_sha256",
                                      "selector_sha256", "image_sha256")), "missing approval pin")
    closure = plan["source_closure"]
    need(type(closure) is dict and 8 <= len(closure) <= 256, "source closure is incomplete")
    required = {str(OPT / p) for p in (
        "core-auth2-one-job/worker/tools/strix_pilot.py",
        "core-auth2-one-job/worker/tools/strix_core_custody_launcher.py",
        "tools/runner_fleet/custody_coexistence.py",
        "tools/runner_fleet/custody_transition_issuer.py",
        "custody-v2/custody_transition.py", "custody-v2/custody_transition_gate.py",
        "custody-v2/state.py", "core-auth2-one-job/strix_core_one_job.py",
        "core-auth2-one-job/review-2/strix_core_one_job.py",
    )}
    need(required <= set(closure), "fixed source pins missing")
    for path, checksum in ((ARCHIVE_WIRE, ARCHIVE_WIRE_SHA), (ARCHIVE_CHECKER, ARCHIVE_CHECKER_SHA),
                           (V1_COPY, V1_DISPATCHER_SHA), (EMPTY_PACKAGE, EMPTY_PACKAGE_SHA256)):
        need(closure.get(str(path)) == checksum, "archive or legacy evidence pin changed")
    for path, checksum in closure.items():
        p = Path(path)
        need(p.is_absolute() and p.is_relative_to(OPT) and ".." not in p.parts
             and digest(checksum), "unreviewed source path")
    return plan


def inspect_installation(plan_digest, *, withdrawn=False):
    """Read-only preflight; the production issuer/gates recheck actual seals."""
    plan = parse_plan(read_pin(PLAN_PATH, plan_digest, immutable=True))
    for path, checksum in plan["source_closure"].items():
        read_pin(Path(path), checksum, immutable=Path(path) in (ARCHIVE_WIRE, V1_COPY))
    active = OPT / "custody-v2/active-core-transition.json"
    acl_path = active
    if withdrawn:
        need(not os.path.lexists(active), "an active selection already exists")
        acl_path = EVIDENCE / ("activation-withdrawn-sha256-" + plan["activation_sha256"] + ".json")
    activation = json.loads(read_pin(acl_path, plan["activation_sha256"], immutable=True))
    selector = json.loads(read_pin(IMAGES / "dispatcher-transition-v2/selection.json",
                                   plan["selector_sha256"], immutable=True))
    need(activation.get("selector_sha256") == plan["selector_sha256"], "unrelated activation")
    cohort = {k: SCOPE[k] for k in ("repository", "run_id", "attempt", "workflow_id", "head_sha")}
    cohort["job_ids"] = [SCOPE["job_id"]]
    need(canon(selector.get("job_cohort")) == canon(cohort), "selector is not an exact singleton")
    d = plan["issuer_request_sha256"]
    read_pin(IMAGES / "dispatcher-transition-approvals" / (d + ".json"), d, immutable=True)
    read_pin(IMAGES / "ordinary-generation-v1" / ("sha256-" + plan["image_sha256"])
             / "qualification.json", V1_RECEIPT, immutable=True)
    return plan


def require_queued(plan, run, job, workflow_blob):
    repo = run.get("repository") or {}
    need(repo.get("id") == plan["repository_id"] and repo.get("full_name") == SCOPE["repository"],
         "repository drift")
    expected_run = {"id": SCOPE["run_id"], "run_attempt": SCOPE["attempt"], "event": "push",
                    **{k: SCOPE[k] for k in ("workflow_id", "head_sha", "head_branch")}}
    expected_job = {"id": SCOPE["job_id"], "run_id": SCOPE["run_id"], "run_attempt": SCOPE["attempt"],
                    "head_sha": SCOPE["head_sha"], "name": SCOPE["name"], "status": "queued"}
    need(all(canon(run.get(k)) == canon(v) for k, v in expected_run.items())
         and workflow_blob == SCOPE["workflow_blob"], "run, attempt, head or workflow drift")
    need(all(canon(job.get(k)) == canon(v) for k, v in expected_job.items())
         and not job.get("runner_id") and not job.get("runner_name"), "job claimed or changed")


def claim_once(directory, plan_digest):
    """Create a durable no-replace claim. Any ambiguous result stays consumed."""
    need(digest(plan_digest), "invalid approval digest")
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        raw = canon({"scope": SCOPE, "approval_sha256": plan_digest})
        try:
            handle = os.open("attempt-consumed.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                             os.O_NOFOLLOW | os.O_CLOEXEC, 0o400, dir_fd=fd)
        except FileExistsError as exc:
            raise Refused("one existing attempt already consumed") from exc
        with os.fdopen(handle, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(fd)
        return sha(raw)
    finally:
        os.close(fd)


@contextmanager
def supervisor_lock(directory):
    fd = os.open(Path(directory) / "supervisor.lock", os.O_CREAT | os.O_RDWR |
                 os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def rollback_report(rows, *, claim_digest, original_digest, runner_removed, guest_stopped):
    need(digest(claim_digest) and original_digest == V1_RECEIPT, "unknown v1 or claim evidence")
    joined = [r for r in rows if r.get("repository") == "runspindle-core"
              and r.get("requested_job") == SCOPE["job_id"]]
    need(all(r.get("phase") == "destroyed" for r in rows) and len(joined) <= 1
         and runner_removed is True and guest_stopped is True, "uncertain teardown; no rollback")
    if joined:
        details = joined[0].get("details") or {}
        need(details.get("run_id") == SCOPE["run_id"] and details.get("workflow_id") == SCOPE["workflow_id"],
             "wrong teardown identity")
    return canon({"scope": SCOPE, "claim_sha256": claim_digest, "original_receipt_sha256": original_digest,
                  "destroyed_rows": len(joined), "runner_removed": True, "guest_stopped": True})


def one_reviewed_attempt(plan_digest, read_live_as_service_user, launch_as_service_user):
    """Root entry invoked by reviewed installer wrapper, with trusted callbacks.

    The callbacks are part of the reviewed supervisor closure, never input
    to the approval. Only the existing ordinary service identity may reach
    GitHub or invoke the exact worker. Both real custody gates still run.
    """
    need(os.geteuid() == 0, "root supervisor required")
    plan = inspect_installation(plan_digest)
    root_path(EVIDENCE)
    with supervisor_lock(EVIDENCE):
        require_queued(plan, *read_live_as_service_user())
        need(inspect_installation(plan_digest) == plan, "preflight changed")
        claim_once(EVIDENCE, plan_digest)
        return launch_as_service_user(plan, dict(SCOPE))


def require_root_channel(fd):
    with socket.socket(fileno=fd) as channel:
        wire = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        peer_pid, peer_uid, _ = struct.unpack("3i", wire)
        need(peer_uid == 0 and peer_pid == os.getppid(), "untrusted supervisor peer")


def _service(mode, plan):
    """One privilege-dropped Python child, fixed imports and existing gh auth."""
    import grp
    import pwd
    import subprocess
    account = pwd.getpwnam("standard")
    fleet = grp.getgrnam("runspindle-fleet").gr_gid
    # No delegated root environment, credentials, PYTHONPATH or working tree.
    environment = {"HOME": account.pw_dir, "USER": account.pw_name,
                   "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "GH_PROMPT_DISABLED": "1"}
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with parent, child:
        argv = ["/usr/bin/python3", "-I", "-B", str(SUPERVISOR),
                mode, str(child.fileno())]
        return subprocess.run(argv, input=canon(plan), env=environment, cwd="/",
            user=account.pw_uid, group=account.pw_gid, extra_groups=[fleet], check=True,
            pass_fds=(child.fileno(),), stdout=subprocess.PIPE if mode == "observe" else None,
            timeout=75 if mode == "observe" else None)


def installed_supervisor(plan_digest):
    """Invoke from root only after the wrapper and packet have been approved."""
    def read_live():
        return json.loads(_service("observe", plan).stdout)
    def launch(checked, _scope):
        return _service("launch", checked).returncode
    plan = inspect_installation(plan_digest)
    return one_reviewed_attempt(plan_digest, read_live, launch)


def prepare_archive_wire(dispatch, *, wire=ARCHIVE_WIRE, checker=ARCHIVE_CHECKER):
    """Load the exact reviewed existing teardown coordinator before admission."""
    # Paths are injected only by the explicitly separate unit fixture.
    read_pin(checker, ARCHIVE_CHECKER_SHA)
    source = read_pin(wire, ARCHIVE_WIRE_SHA, immutable=True)
    ns = {"__name__": "_auth2_reviewed_archive_wire"}
    exec(compile(source, str(wire), "exec", dont_inherit=True), ns)
    need(ns.get("CHECKER") == checker, "archive wire checker path changed")
    old_dispose = dispatch.dispose_stopped_payload
    old_seal = dispatch.seal_retained_archive
    ns["wire"](dispatch, lambda resource: ns["privileged_receipt"](resource, ARCHIVE_CHECKER_SHA))
    need(dispatch.dispose_stopped_payload is not old_dispose
         and dispatch.seal_retained_archive is not old_seal, "archive wire was not installed")


def check_archive_authorization():
    import subprocess
    # sudo -l is a permission check, not an invocation of the privileged
    # checker. Refuse a worker that could only fail after reserving a guest.
    result = subprocess.run(["/usr/bin/sudo", "-n", "-l", "/usr/bin/python3", "-I",
                             str(ARCHIVE_CHECKER), "0" * 32],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    need(result.returncode == 0, "archive checker not authorized for exact service identity")


def _service_entry(mode, root_fd):
    require_root_channel(root_fd)
    import grp
    import pwd
    import sys
    from types import SimpleNamespace
    account = pwd.getpwnam("standard")
    need(os.geteuid() == account.pw_uid and grp.getgrnam("runspindle-fleet").gr_gid in os.getgroups(),
         "wrong worker service identity")
    plan = parse_plan(sys.stdin.buffer.read(1_048_576))
    sys.path[:0] = [str(EVIDENCE / "worker"), str(OPT / "tools")]
    from tools import strix_pilot, strix_core_custody_launcher as launcher
    from tools.runner_fleet.github_jobs import Route
    route = Route(SCOPE["repository"], plan["repository_id"], SCOPE["workflow_id"], SCOPE["workflow_blob"])
    launcher.prepare_worker_startup_imports(read_pin)
    prepare_archive_wire(strix_pilot)
    check_archive_authorization()
    if mode == "observe":
        attempt, jobs = strix_pilot.queued_jobs(
            strix_pilot.api, route, SCOPE["run_id"], actor_ids={strix_pilot.OWNER},
        )
        need(sum(j["id"] == SCOPE["job_id"] for j in jobs) == 1, "exact job not in admitted queue")
        base = "/repos/" + SCOPE["repository"] + "/actions/"
        run = strix_pilot.api("GET", base + "runs/" + str(SCOPE["run_id"]))
        job = strix_pilot.api("GET", base + "jobs/" + str(SCOPE["job_id"]))
        require_queued(plan, run, job, attempt.workflow_blob)
        sys.stdout.buffer.write(canon([run, job, attempt.workflow_blob]))
        return 0
    if mode == "launch":
        args = SimpleNamespace(lane="direct", route=route, run_id=SCOPE["run_id"], job_id=SCOPE["job_id"])
        return launcher.launch_exact_core(args, activation_sha256=plan["activation_sha256"],
                                          attempt=SCOPE["attempt"], head_sha=SCOPE["head_sha"])
    raise Refused("unknown service child mode")


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3 and sys.argv[1] in ("inspect", "inspect-withdrawn", "run"):
        need(os.geteuid() == 0 and digest(sys.argv[2]), "root and exact approval digest required")
        need(Path(__file__) == SUPERVISOR, "not the versioned installed supervisor")
        if sys.argv[1] in ("inspect", "inspect-withdrawn"):
            inspect_installation(sys.argv[2], withdrawn=sys.argv[1] == "inspect-withdrawn")
            print("one-job installation pins verified; no writes")
        else:
            sys.exit(installed_supervisor(sys.argv[2]))
    elif len(sys.argv) == 3 and sys.argv[1] in ("observe", "launch"):
        need(Path(__file__) == SUPERVISOR, "not the fixed installed wrapper")
        sys.exit(_service_entry(sys.argv[1], int(sys.argv[2])))
    else:
        raise SystemExit("expected inspect[-withdrawn] APPROVAL_SHA256 or run APPROVAL_SHA256")
