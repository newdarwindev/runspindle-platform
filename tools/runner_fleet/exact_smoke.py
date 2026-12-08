"""One-use admission identity for the alternate-image checkout smoke.

Loading this contract grants no authority. The operator must obtain separate
review/installation/admission approval; no watched route or pin is changed.
"""
from dataclasses import dataclass
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from .github_jobs import Route, RoutingError

IMAGE_PATH = "/var/lib/runspindle-fleet/images/candidate-a8e34d47c637.qcow2"
IMAGE_SHA = "7aee2fa14bb8c5546dc42a80197858fa787f585c8920ec76404ca245b0be66a9"
MANIFEST = "candidate-a8e34d47c6375cae4fad755b325fecab2c238583.json"
MANIFEST_SHA256 = "8df624632148948c8050d36b6d48e21557c7540dd2ee31f4e3d2318c643983c1"
EVIDENCE_ROOT = Path("/srv/builds/runspindle-quality/exact-smoke")


def persist_report(report, directory=EVIDENCE_ROOT):
    """Atomically retain a checksummed report without overwriting prior evidence."""
    identity = report.get("exact_smoke")
    if type(identity) is not dict:
        raise RoutingError("exact smoke report identity unavailable")
    smoke = Smoke(**identity)
    directory = Path(directory)
    if directory.is_symlink() or not directory.is_dir():
        raise RoutingError("exact smoke evidence directory unavailable")
    directory = directory.resolve(strict=True)
    if not directory.is_relative_to(Path("/srv/builds")):
        raise RoutingError("exact smoke evidence must stay on build volume")
    report_bytes = json.dumps(report, sort_keys=True, separators=(",", ":"),
                              ensure_ascii=False).encode("utf-8")
    envelope = {
        "schema": "runspindle.exact-smoke-report.v1",
        "report_sha256": hashlib.sha256(report_bytes).hexdigest(),
        "report": report,
    }
    payload = (json.dumps(envelope, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    name = f"run-{smoke.run_id}-attempt-{smoke.attempt}-job-{smoke.job_id}.json"
    descriptor, temporary = tempfile.mkstemp(prefix=".exact-smoke-", dir=directory)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        destination = directory / name
        # Hard-link publication is atomic and fails if evidence already exists.
        os.link(temporary, destination, follow_symlinks=False)
        os.unlink(temporary)
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        observed = destination.read_bytes()
        if observed != payload or hashlib.sha256(observed).hexdigest() != hashlib.sha256(payload).hexdigest():
            raise RoutingError("exact smoke evidence readback changed")
        return destination, hashlib.sha256(observed).hexdigest()
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise

@dataclass(frozen=True)
class Smoke:
    owner_id: int
    repository: str
    repository_id: int
    ref: str
    sha: str
    workflow_id: int
    workflow_blob: str
    run_id: int
    attempt: int
    job_id: int
    label: str

    def __post_init__(self):
        if (self.owner_id != 329000935
                or self.repository != "newdarwindev/runspindle-platform"
                or self.repository_id != 1456482803
                or self.workflow_id != 417676339
                or not isinstance(self.ref, str)
                or re.fullmatch(r"refs/heads/ci/checkout-smoke-[a-z0-9-]+", self.ref) is None
                or any(type(v) is not int or v <= 0 for v in
                       (self.owner_id, self.repository_id, self.workflow_id,
                        self.run_id, self.attempt, self.job_id))
                or any(not isinstance(v, str) or re.fullmatch(r"[a-f0-9]{40}", v) is None
                       for v in (self.sha, self.workflow_blob))
                or self.label != f"runspindle-strix-direct-{self.run_id}-{self.attempt}-quality"):
            raise RoutingError("invalid exact smoke admission")

    @property
    def route(self):
        return Route(self.repository, self.repository_id, self.workflow_id, self.workflow_blob)

    def verify_manifest(self, manifest, manifest_sha256):
        if (manifest_sha256 != MANIFEST_SHA256
                or manifest.get("candidate_path") != IMAGE_PATH
                or manifest.get("sha256") != IMAGE_SHA):
            raise RoutingError("exact smoke manifest differs from sealed alternate")

    def verify(self, attempt, jobs):
        if (attempt.route != self.route or attempt.run_id != self.run_id
                or attempt.attempt != self.attempt or attempt.sha != self.sha
                or attempt.workflow_blob != self.workflow_blob or len(jobs) != 1):
            raise RoutingError("exact smoke run or job inventory changed")
        job, = jobs
        if (job.get("id") != self.job_id or job.get("head_sha") != self.sha
                or job.get("run_id") != self.run_id or job.get("run_attempt") != self.attempt
                or job.get("name") != "validation / quality"
                or job.get("labels") != [self.label] or job.get("status") != "queued"
                or job.get("runner_id") not in (None, 0) or job.get("runner_name")):
            raise RoutingError("exact smoke job changed or already assigned")
        return job

    def verify_readback(self, result):
        lines = result.stdout.splitlines() if isinstance(result.stdout, str) else []
        if (result.returncode != 0 or len(lines) != 4
                or lines[0] != self.sha or lines[1] != self.workflow_blob
                or re.fullmatch(r"v24\.[0-9]+\.[0-9]+", lines[2]) is None
                or lines[3] != "checkout_node24_process_start=verified"):
            raise RoutingError("exact smoke independent source/runtime readback failed")

    @staticmethod
    def worker_baseline_script():
        return """set -eu
python3 - <<'WORKERBASE'
import json
from pathlib import Path
logs = sorted(p.name for p in Path('/home/runner/runner/_diag').glob('Worker_*.log'))
if len(logs) > 256:
    raise SystemExit('Worker log inventory exceeds bound')
print(json.dumps(logs, separators=(',', ':')))
WORKERBASE
"""

    @staticmethod
    def parse_worker_baseline(result):
        try:
            if result.returncode != 0 or not isinstance(result.stdout, str) or len(result.stdout) > 16384:
                raise ValueError
            names = json.loads(result.stdout)
            if (type(names) is not list or len(names) > 256 or names != sorted(set(names))
                    or any(type(name) is not str or re.fullmatch(r"Worker_[A-Za-z0-9_.-]+\.log", name) is None
                           for name in names)):
                raise ValueError
            return tuple(names)
        except (ValueError, TypeError, AttributeError):
            raise RoutingError("exact smoke Worker baseline unavailable") from None

    def readback_script(self, worker_baseline):
        # Only fixed paths and previously validated hex SHA values enter shell.
        import inspect
        if (type(worker_baseline) is not tuple or len(worker_baseline) > 256
                or any(type(name) is not str or re.fullmatch(r"Worker_[A-Za-z0-9_.-]+\.log", name) is None
                       for name in worker_baseline)):
            raise RoutingError("invalid exact smoke Worker baseline")
        runtime_parser = inspect.getsource(node24_checkout_invocation)
        fresh_parser = inspect.getsource(fresh_checkout_invocation)
        return f"""set -eu
cd /home/runner/runner/_work/runspindle-platform/runspindle-platform
test "$(git rev-parse HEAD)" = '{self.sha}'
test "$(git hash-object .github/workflows/validation.yml)" = '{self.workflow_blob}'
test -z "$(git status --porcelain)"
git rev-parse HEAD
git hash-object .github/workflows/validation.yml
/home/runner/runner/externals/node24/bin/node --version
python3 - <<'NODEPROOF'
from pathlib import Path
{runtime_parser}
{fresh_parser}
found = fresh_checkout_invocation(Path('/home/runner/runner/_diag'), {list(worker_baseline)!r})
if not found:
    raise SystemExit('No checkout Node 24 runner process-start evidence')
print('checkout_node24_process_start=verified')
NODEPROOF
"""


def node24_checkout_invocation(text):
    """Require runner process telemetry, not a command echoed by a job step."""
    import re
    # actions/runner v2.338.2 d1eb12d4: ProcessInvokerWrapper initializes
    # the SDK invoker with RunnerService.Trace (TraceName = GetType().Name).
    prefix = r"^\[[^\]\r\n]+ INFO ProcessInvokerWrapper\]\s+"
    starts = list(re.finditer(prefix + r"Starting process:\s*$", text, re.MULTILINE))
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(text)
        block = text[match.end():min(end, match.end() + 8192)]
        checks = (
            r"File name: '/home/runner/runner/externals/node24/bin/node'",
            'Arguments:\\ \'"/home/runner/runner/_work/_actions/actions/checkout/93cb6efe18208431cddfb8368fd83d5badbf9bfd/dist/index\\.js"\'',
            r"Process started with process id [1-9][0-9]*, waiting for process exit\.",
        )
        if all(re.search(prefix + value + r"\s*$", block, re.MULTILINE) for value in checks):
            return True
    return False


def fresh_checkout_invocation(directory, worker_baseline):
    """Only a new bounded Worker log can prove this guest's checkout process."""
    for path in directory.glob('Worker_*.log'):
        if path.name in worker_baseline or path.is_symlink() or not path.is_file():
            continue
        if path.stat().st_size > 8 * 1024 * 1024:
            continue
        if node24_checkout_invocation(path.read_text(errors='replace')):
            return True
    return False
