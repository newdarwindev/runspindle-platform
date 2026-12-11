"""Offline-only cross-process fixture; do not import into a fleet service."""
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import strix_manager_claim as gate  # noqa: E402

_PREFIX = "strix-offline-successor-fixture."
_JOB_NAMES = ("quality", "component", "aggregate")
_FIRST = 801
_GENERATION = 4
_SCOPE_OBSERVATION = {"repository": "fixture/repository", "run": 177, "attempt": 1,
                      "image": "a"*64, "workflow": "b"*40, "head": "c"*40}
# A test constant, not a deployment credential or authorization transport.
_SCOPE_PIN = sha256(gate.raw(_SCOPE_OBSERVATION)).hexdigest()
_APPROVAL_FIXTURE = sha256(b"explicit synthetic input for this model only").hexdigest()
_FAULTS = {"none", "manager-not-held", "custody-not-held", "wrong-job", "wrong-generation",
           "exit-before-ack", "exit-after-ack", "assignment-drift", "failed", "teardown-missing",
           "receipt-replayed"}


def _need(ok, message):
    if not ok:
        raise gate.Refused(message)


def _base(path):
    path = Path(path)
    _need(path.parent == Path("/tmp") and path.name.startswith(_PREFIX)
          and path == path.resolve(strict=True), "refusing workspace outside the private fixture")
    st = path.lstat()
    _need(stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) == 0o700,
          "fixture workspace permissions differ")
    return path


def _readonly(root, name, *, mode=None):
    _need(re.fullmatch(r"[a-z0-9.-]+", name) is not None, "invalid fixture filename")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(file_fd, "rb") as f:
            st = os.fstat(f.fileno())
            _need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.getuid()
                  and (mode is None or stat.S_IMODE(st.st_mode) == mode)
                  and st.st_size <= 65536, "untrusted fixture receipt")
            return f.read(65537)
    finally:
        os.close(directory)


def _one_file(root, name, raw, *, mode=0o400):
    _need(re.fullmatch(r"[a-z0-9.-]+", name) is not None, "invalid fixture filename")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     mode, dir_fd=directory)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.fsync(directory)
        _need(_readonly(root, name, mode=mode) == raw, "durable fixture readback did not match")
    finally:
        os.close(directory)


def _request(job, generation):
    return sha256(gate.raw({"fixture_scope": _SCOPE_PIN, "fixture_approval": _APPROVAL_FIXTURE,
                            "generation": generation, "run": 177, "attempt": 1, "job": job,
                            "memory_limit_bytes": 7*(1 << 30), "lifetime_seconds": 1500})).hexdigest()


def _claim_name(job):
    # The key is the exact run/attempt/job, not the generation.
    return f"fixture-claim-177-1-{job}.json"


def _archive_bytes(job, runner):
    return gate.raw({"synthetic_serial": True, "job": job, "runner": runner})


def _result(job, claim):
    runner = 701 + (job - _FIRST)
    return {"job": job, "run": 177, "attempt": 1, "generation": _GENERATION,
            "scope_sha256": _SCOPE_PIN, "claim_sha256": claim, "conclusion": "success",
            "runner_id": runner, "ledger_runner_id": runner,
            "guest_stop": True, "payload_disposal": True, "registration_removal": True,
            "sealed_serial_sha256": sha256(_archive_bytes(job, runner)).hexdigest()}


def _worker(root, peer, job, fault):
    _base(root)
    _need(_FIRST <= job < _FIRST + len(_JOB_NAMES) and fault in _FAULTS, "out of scope fixture worker")
    generation = _GENERATION + (fault == "wrong-generation")
    requested_job = job + (fault == "wrong-job")
    lock_paths = (root / "custody.lock", root / "manager.lock")
    lock_fds = [os.open(path, os.O_RDWR | os.O_NOFOLLOW) for path in lock_paths]
    try:
        if fault != "custody-not-held":
            fcntl.flock(lock_fds[0], fcntl.LOCK_EX | fcntl.LOCK_NB)
        if fault != "manager-not-held":
            fcntl.flock(lock_fds[1], fcntl.LOCK_EX | fcntl.LOCK_NB)
        if fault == "exit-before-ack":
            return
        request = _request(requested_job, generation)
        claim = gate.check_before_admission(peer, request, timeout=3)
        if fault == "exit-after-ack":
            return
        outcome = _result(job, claim)
        if fault == "assignment-drift":
            outcome["ledger_runner_id"] += 1
        if fault == "failed":
            outcome["conclusion"] = "failure"
        if fault == "teardown-missing":
            outcome["registration_removal"] = False
        if fault == "receipt-replayed":
            outcome = _result(_FIRST, claim)
        _one_file(root, f"fixture-serial-{job}", _archive_bytes(job, outcome["runner_id"]))
        _one_file(root, f"fixture-result-{job}.json", gate.raw(outcome))
    finally:
        for fd in reversed(lock_fds):
            os.close(fd)


def _invoke(root, job, fault):
    manager, custody = root / "manager.lock", root / "custody.lock"
    request = _request(job, _GENERATION)
    manager_id, custody_id = gate.manager_identity(manager), gate.manager_identity(custody)
    owner = os.getuid()
    parent, worker = gate.channel_pair()
    with parent, worker:
        argv = [sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                "--internal-fixture-worker", str(root), str(worker.fileno()), str(job), fault]
        # No inherited account/runner/credential variables. Only the fixture socket is passed.
        env = {"PATH": "/usr/bin:/bin", "LANG": "C"}
        with subprocess.Popen(argv, env=env, cwd=root, pass_fds=(worker.fileno(),),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as child:
            worker.close()

            def mark():
                _need(gate.manager_identity(custody) == custody_id
                      and gate.kernel_has_lock(child.pid, custody_id, Path("/proc/locks").read_text()),
                      "actual worker does not hold the exact fixture custody lock")
                raw = gate.raw({"job": job, "run": 177, "attempt": 1, "generation": _GENERATION,
                                "request_sha256": request, "scope_sha256": _SCOPE_PIN})
                _one_file(root, _claim_name(job), raw)
                return sha256(raw).hexdigest()

            try:
                claim = gate.authorizes(parent, pid=child.pid, uid=owner, gid=os.getgid(),
                                       path=manager, expected=manager_id, scope_digest=request,
                                       create_claim=mark, timeout=3)
            finally:
                parent.close()
                try:
                    code = child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)
                    raise gate.Refused("fixture child did not terminate") from None
            _need(code == 0, "fixture worker failed; preserve claim")
    # Independent fixture readback, never trusts process exit alone.
    result = _readonly(root, f"fixture-result-{job}.json", mode=0o400)
    expected = _result(job, claim)
    _need(result == gate.raw(expected), "fixture terminal result or teardown disagrees")
    archive = _readonly(root, f"fixture-serial-{job}", mode=0o400)
    _need(sha256(archive).hexdigest() == expected["sealed_serial_sha256"],
          "fixture sealed archive checksum disagrees")
    for path in (custody, manager):
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
    return job


def _synthetic_fixture(root, *, fault, count, approved, replay, fault_index):
    _base(root)
    for name in ("custody.lock", "manager.lock"):
        _one_file(root, name, b"", mode=0o600)
    finished = []
    try:
        _need(approved == _APPROVAL_FIXTURE, "separate synthetic fixture approval unavailable")
        _need(fault in _FAULTS and type(count) is int and 1 <= count <= len(_JOB_NAMES)
              and type(fault_index) is int and 0 <= fault_index < count,
              "unsupported fixture dimension")
        for index in range(count):
            job = _FIRST + index
            if replay and index == 0:
                # Preserve the existing durable marker and exercise no-replace under the locks.
                _one_file(root, _claim_name(job), b"previously spent fixture record")
            finished.append(_invoke(root, job, fault if index == fault_index else "none"))
    except (ValueError, OSError, TimeoutError):
        return {"fixture_only": True, "status": "stopped", "completed": finished,
                "claimed": sorted(int(path.stem.rsplit("-", 1)[1])
                                  for path in root.glob("fixture-claim-177-1-*.json")),
                "previous_marker_preserved": (
                    replay and _readonly(root, _claim_name(_FIRST), mode=0o400)
                    == b"previously spent fixture record"
                )}
    return {"fixture_only": True, "status": "passed", "completed": finished,
            "claimed": sorted(int(path.stem.rsplit("-", 1)[1])
                              for path in root.glob("fixture-claim-177-1-*.json")),
            "previous_marker_preserved": False}


def run_fixture(fault="none", *, count=3, approved=True, replay=False, fault_index=0):
    """Own one private scratch directory from creation to teardown."""
    _need(os.geteuid() != 0, "never run a synthetic fixture as root")
    with TemporaryDirectory(prefix=_PREFIX, dir="/tmp") as path:
        return _synthetic_fixture(Path(path), fault=fault, count=count,
                                  approved=_APPROVAL_FIXTURE if approved is True else None,
                                  replay=replay, fault_index=fault_index)


def main(argv):
    _need(os.geteuid() != 0, "never run a synthetic fixture as root")
    if argv == ["--self-test"]:
        result = run_fixture()
        print(json.dumps(result, sort_keys=True))
        return 0 if result["status"] == "passed" else 2
    if len(argv) == 5 and argv[0] == "--internal-fixture-worker":
        with socket.socket(fileno=int(argv[2])) as peer:
            _need(peer.family == socket.AF_UNIX and peer.type == socket.SOCK_SEQPACKET,
                  "inherited fixture worker socket required")
            _worker(Path(argv[1]), peer, int(argv[3]), argv[4])
        return 0
    raise SystemExit("only --self-test is supported; no live entrypoint")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
