"""Unregistered first-quality launch adapter. Never use as a direct sudo entrypoint."""
from dataclasses import dataclass
import fcntl
from hashlib import sha256
import json
import os
import pwd
from pathlib import Path
import re
import stat
import struct
import subprocess

from tools import core_successor_issuer as escrow
from tools import strix_manager_claim as gate

_ENTRY = "worker_entry.py"
_REQUIRED_CODE = {_ENTRY, "tools/strix_pilot.py", "tools/strix_manager_claim.py",
                  "tools/runner_fleet/host_helper.py", "tools/core_successor_launcher.py",
                  "tools/core_successor_issuer.py", "tools/core_custody_epoch4/custody_transition_gate.py",
                  "tools/core_successor_activation_handoff.py", "tools/core_successor_provider_binding.py",
                  "tools/core_successor_gate_abi.py", "tools/core_successor_worker_entry.py",
                  "tools/core_successor_runtime_bootstrap.py", "worker-runtime.json",
                  "tools/core_custody_epoch4/custody_transition.py", "tools/core_custody_epoch4/state.py",
                  "fleet/direct-routes.json"}


class LaunchRefused(ValueError):
    """Preserve exact state; a refused or uncertain claim must not be retried."""


def _need(ok, message):
    if not ok:
        raise LaunchRefused(message)


def _sha(raw):
    return sha256(raw).hexdigest()


def _pin(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _positive(value):
    return type(value) is int and value > 0


def _same(a, b):
    return gate.raw(a) == gate.raw(b)


@dataclass(frozen=True)
class DetachedLaunchPins:
    """Trusted root deployment pins, never inferred from request/escrow bytes."""

    namespace_identity: tuple[int, int]
    closure_identity: tuple[int, int]
    approval_sha256: str
    escrow_sha256: str
    closure_sha256: str
    interpreter_sha256: str
    spent_before_sha256: str
    next_job_id: int
    worker_uid: int
    worker_gid: int
    worker_groups: tuple[int, ...]
    custody_path: Path
    custody_identity: tuple[int, ...]
    manager_path: Path
    manager_identity: tuple[int, ...]
    custody_mode: str = "READ"
    manager_mode: str = "WRITE"


def _valid_id(value):
    return type(value) is tuple and len(value) == 2 and all(_positive(x) for x in value)


def _check_detached(pins):
    _need(type(pins) is DetachedLaunchPins and _valid_id(pins.namespace_identity)
          and _valid_id(pins.closure_identity) and all(_pin(d) for d in (
              pins.approval_sha256, pins.escrow_sha256, pins.closure_sha256,
              pins.interpreter_sha256, pins.spent_before_sha256,
          )), "reviewed external pins missing")
    _need(all(_positive(i) for i in (pins.next_job_id, pins.worker_uid, pins.worker_gid))
          and type(pins.worker_groups) is tuple and all(_positive(i) for i in pins.worker_groups),
          "worker must be a pinned non-root identity")
    identities = (pins.custody_identity, pins.manager_identity)
    paths = (pins.custody_path, pins.manager_path)
    _need(all(isinstance(p, Path) and p.is_absolute() for p in paths)
          and all(type(i) is tuple and len(i) == 5 and
                  all(type(x) is int and x >= 0 for x in i) for i in identities)
          and identities[0][:2] != identities[1][:2] and paths[0] != paths[1],
          "two distinct reviewed operational locks required")
    _need(pins.custody_mode == "READ" and pins.manager_mode == "WRITE",
          "custody must be shared READ and manager must be exclusive WRITE")


def _parse(raw, keys):
    return escrow._read_json(raw, keys)


def bind_launch(pins, approval_raw, escrow_raw, manifest_raw):
    """Bind separate launch authority to readback of an *issue-only* escrow."""
    _check_detached(pins)
    _need((_sha(approval_raw), _sha(escrow_raw), _sha(manifest_raw))
          == (pins.approval_sha256, pins.escrow_sha256, pins.closure_sha256),
          "separate launch approval, sealed escrow or closure digest changed")
    latest = _parse(approval_raw, {
        "kind", "generation", "job_id", "job_name", "scope", "escrow_sha256",
        "installed_manifest_sha256", "interpreter_sha256", "spent_before_sha256", "guard",
    })
    old = _parse(escrow_raw, {
        "kind", "generation", "job_id", "scope", "issuer_sha256", "old_spent_sha256",
        "source_sha256", "approval_sha256", "policy_sha256", "preflight_sha256", "execution_authority",
    })
    _need(latest["kind"] == "external-core-successor-first-quality-launch"
          and latest["job_name"] == "validation / quality"
          and old["kind"] == "private-core-successor-issued-escrow-no-launch-authority"
          and old["execution_authority"] is False
          and all(type(r["generation"]) is int and r["generation"] == 4
                  and type(r["job_id"]) is int and r["job_id"] == pins.next_job_id
                  for r in (old, latest))
          and all(latest[k] == v for k,v in {
              "escrow_sha256": pins.escrow_sha256, "installed_manifest_sha256": pins.closure_sha256,
              "interpreter_sha256": pins.interpreter_sha256, "spent_before_sha256": pins.spent_before_sha256,
          }.items()) and old["old_spent_sha256"] == pins.spent_before_sha256
          and _same(latest["scope"], old["scope"])
          and _same(latest["guard"], {"max_parallel": 1, "memory_limit_bytes": 7*(1 << 30),
                                      "runtime_max_seconds": 1500}), "wrong explicit launch approval")
    scope = latest["scope"]
    _need(type(scope) is dict and set(scope) == {
        "repository", "run_id", "attempt", "head_sha", "workflow_blob", "image_sha256",
    } and type(scope["repository"]) is str and scope["repository"].count("/") == 1
      and all(scope["repository"].split("/")) and _positive(scope["run_id"]) and _positive(scope["attempt"])
      and all(type(scope[k]) is str and re.fullmatch(r"[a-f0-9]{40}",scope[k]) is not None
              for k in ("head_sha", "workflow_blob"))
      and _pin(scope["image_sha256"]), "invalid exact Core scope")
    manifest = _parse(manifest_raw, {"schema_version", "files"})
    _need(type(manifest["schema_version"]) is int and manifest["schema_version"] == 1,
          "unknown installed closure manifest schema")
    files = manifest["files"]
    _need(type(files) is dict and _REQUIRED_CODE <= files.keys() and len(files) <= 512
          and all(type(path) is str and re.fullmatch(
              r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*(/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*",path
          ) is not None and "__pycache__" not in path.split("/")
                  and not path.endswith((".pyc", ".pyo")) and _pin(pin)
                  for path,pin in files.items()), "full reviewed code closure missing")
    mapping = {"launcher.py": _ENTRY, "worker.py": "tools/strix_pilot.py",
               "custody.py": "tools/core_custody_epoch4/custody_transition_gate.py",
               "host_helper.py": "tools/runner_fleet/host_helper.py",
               "issuer.py": "tools/core_successor_issuer.py", "route.json": "fleet/direct-routes.json"}
    _need(type(old["source_sha256"]) is dict and old["source_sha256"].keys() == mapping.keys()
          and all(old["source_sha256"][role] == files[path] for role,path in mapping.items())
          and old["issuer_sha256"] == files[mapping["issuer.py"]],
          "installed closure differs from the independently reviewed escrow pins")
    return latest, files


def verify_closed_tree(directory_fd, files, *, identity, owner=0, immutable=True):
    """Read and hash *every* separately pinned leaf; reject all unexpected imports."""
    root = os.fstat(directory_fd)
    _need((root.st_dev,root.st_ino) == identity, "detached source tree inode differs")
    seen = set()
    known_dirs = {"/".join(name.split("/")[:i]) for name in files
                  for i in range(1,len(name.split("/")))}

    def visit(parent, prefix):
        st = os.fstat(parent)
        _need(stat.S_ISDIR(st.st_mode) and st.st_uid == owner and st.st_dev == root.st_dev
              and stat.S_IMODE(st.st_mode) == 0o555 and escrow._no_acl(parent),
              "source tree ownership or mode differs")
        for name in os.listdir(parent):
            rel = prefix + name
            if rel in known_dirs:
                fd = os.open(name, escrow._DIRECTORY, dir_fd=parent)
                try:
                    visit(fd, rel + "/")
                finally:
                    os.close(fd)
                continue
            _need(rel in files and rel not in seen, "unexpected file or import in installed closure")
            fd = os.open(name, escrow._READ, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                old = os.fstat(fd)
                exact_empty=rel=="tools/strix_ordinary/__init__.py" and files[rel]==_sha(b"")
                _need(stat.S_ISREG(old.st_mode) and old.st_uid == owner and old.st_dev == root.st_dev
                      and old.st_nlink == 1 and stat.S_IMODE(old.st_mode) == 0o444
                      and (0 < old.st_size <= 24*1024*1024 or old.st_size==0 and exact_empty)
                      and escrow._no_acl(fd),
                      "untrusted imported leaf")
                if immutable:
                    flags = struct.unpack("I", fcntl.ioctl(fd, 0x80086601, struct.pack("I", 0)))[0]
                    _need(flags & 0x10, "imported leaf not immutable")
                digest = sha256()
                length = 0
                for block in iter(lambda: stream.read(1024*1024), b""):
                    length += len(block)
                    _need(length <= old.st_size, "reviewed imported leaf grew")
                    digest.update(block)
                new = os.fstat(fd)
                _need(length == old.st_size and (new.st_size,new.st_mtime_ns,new.st_ctime_ns)
                      == (old.st_size,old.st_mtime_ns,old.st_ctime_ns)
                      and digest.hexdigest() == files[rel], "transitive pinned bytes differ")
            seen.add(rel)

    visit(directory_fd, "")
    _need(seen == files.keys(), "incomplete reviewed closure")


def _verify_queue_readback(row, bound, now):
    scope = bound["scope"]
    _need(type(row) is dict and set(row) == {
        "job_id", "job_name", "scope", "status", "runner_id", "seen_at", "guard",
        "custody_state", "idle_count", "capacity",
    } and type(row["job_id"]) is int and row["job_id"] == bound["job_id"]
       and row["job_name"] == bound["job_name"] and _same(row["scope"], scope)
       and row["status"] == "queued" and type(row["runner_id"]) is int and row["runner_id"] == 0
       and _same(row["guard"], bound["guard"]) and row["custody_state"] == "verified"
       and type(row["idle_count"]) is int and row["idle_count"] == 0
       and _positive(row["seen_at"]) and _positive(now)
       and 0 <= now-row["seen_at"] <= 30, "independent exact queue or custody readback drift")
    capacity = row["capacity"]
    gib = 1 << 30
    floors = {"root_free": 30*gib, "fleet_free": 46*gib + 3*gib//4,
              "thin_pool_free":46*gib + 3*gib//4, "memory_available":13*gib}
    _need(type(capacity) is dict and capacity.keys() == {*floors,"thin_mode","metadata_bp"}
          and all(type(capacity[k]) is int and capacity[k] >= floor for k,floor in floors.items())
          and capacity["thin_mode"] == "rw" and type(capacity["metadata_bp"]) is int
          and 0 <= capacity["metadata_bp"] < 8000, "fresh host capacity below ordinary floors")


def _kernel_holds_mode(pid, identity, mode, lines):
    """Keep the existing WRITE-only manager helper unchanged."""
    if mode not in ("READ", "WRITE"):
        return False
    for line in lines.splitlines():
        parts = line.split()
        if len(parts) != 8 or parts[1:4] != ["FLOCK", "ADVISORY", mode] or parts[4] != str(pid):
            continue
        try:
            major, minor, ino = parts[5].split(":")
            if (int(major,16),int(minor,16),int(ino)) == (
                os.major(identity[0]),os.minor(identity[0]),identity[1]
            ) and parts[6:] == ["0", "EOF"]:
                return True
        except ValueError:
            continue
    return False


def _kernel_handoff(parent, pins, *, pid, request_sha256, mark):
    """An observer cannot manufacture kernel evidence or an acknowledgement."""

    def custody_then_mark():
        _need(tuple(gate.manager_identity(pins.custody_path)) == pins.custody_identity
              and _kernel_holds_mode(pid,pins.custody_identity,pins.custody_mode,
                                     Path("/proc/locks").read_text()),
              "verified child does not hold exact custody lock")
        return mark()

    return gate.authorizes(parent, pid=pid, uid=pins.worker_uid, gid=pins.worker_gid,
                           path=pins.manager_path, expected=list(pins.manager_identity),
                           scope_digest=request_sha256, create_claim=custody_then_mark, timeout=30)


def _terminal(value,bound, claim):
    _need(type(value) is dict and set(value) == {
        "job_id","scope","claim_sha256","terminal","runner_id","ledger_runner_id",
        "guest_stopped","payload_disposed","runner_removed","sealed_custody_verified",
    } and type(value["job_id"]) is int and value["job_id"] == bound["job_id"]
       and _same(value["scope"],bound["scope"]) and value["claim_sha256"] == claim
       and value["terminal"] == "success" and _positive(value["runner_id"])
       and type(value["ledger_runner_id"]) is int and value["ledger_runner_id"] == value["runner_id"]
       and all(value[k] is True for k in (
           "guest_stopped","payload_disposed","runner_removed","sealed_custody_verified",
       )), "terminal assignment, conclusion or independent teardown unverified")
    return {"job_id": bound["job_id"], "runner_id": value["runner_id"], "claim_sha256": claim}


def run_reviewed_first_quality(namespace_fd, closure_fd, pins, observe_queue, observe_terminal,
                               *, epoch_clock, worker_provider_pins=None):
    """Source candidate only. Do not register before external root wrapper qualification.

    Observers are pre-bound by the reviewed external wrapper, never supplied
    by user data. The pinned worker must independently re-observe exact
    GitHub/roster, capacity and policy before asking for its real-lock ACK.
    No observer substitutes for the kernel's two actual lock identities.
    This function has no retry, alternate route, or next-job logic.
    """
    _check_detached(pins)
    _need(os.geteuid() == 0 and all(callable(x) for x in (
        observe_queue,observe_terminal,epoch_clock,
    )), "trusted root wrapper and fixed observers required")
    _need(Path(os.readlink(f"/proc/self/fd/{namespace_fd}")).name == "core-successor-epoch4",
          "wrong additive root namespace")
    from tools import core_successor_provider_binding as binding
    _need(type(worker_provider_pins) is binding.DetachedProviderPins
          and worker_provider_pins.launch_approval_sha256==pins.approval_sha256
          and worker_provider_pins.approved_job_id==pins.next_job_id,
          "independent private worker activation pins are required")
    st = escrow._check_dir(namespace_fd,uid=0,mode=0o700,device=pins.namespace_identity[0])
    _need(st.st_ino == pins.namespace_identity[1], "wrong pinned namespace inode")
    opts={"uid":0,"device":st.st_dev}
    approval_dir = escrow._open_dir(namespace_fd,"approvals",mode=0o500,**opts)
    try:
        issued_dir=escrow._open_dir(namespace_fd,"escrow",mode=0o700,**opts)
        try:
            claim_dir=escrow._open_dir(namespace_fd,"claims",mode=0o700,**opts)
            try:
                return _run_first(approval_dir,issued_dir,claim_dir,closure_fd,pins,
                                  observe_queue,observe_terminal,epoch_clock,opts,worker_provider_pins,
                                  Path(os.readlink(f"/proc/self/fd/{namespace_fd}"))/"worker-activation.json")
            finally:
                os.close(claim_dir)
        finally:
            os.close(issued_dir)
    finally:
        os.close(approval_dir)


def _run_first(approvals, issued_dir, claims, closure_fd, pins, before, after, clock, opts,
               worker_provider_pins, activation_path):
    from tools import core_successor_activation_handoff as handoff
    def approved_bytes():
        return (escrow._read_file(approvals, "first-launch-approval.json",immutable=True,**opts),
                escrow._read_file(issued_dir,f"issued-{pins.next_job_id}.json",immutable=True,**opts),
                escrow._read_file(approvals,"imports.json",immutable=True,**opts))

    initial = approved_bytes()
    bound, files = bind_launch(pins,*initial)
    verify_closed_tree(closure_fd, files, identity=pins.closure_identity)
    self_path=Path(os.readlink(f"/proc/self/fd/{closure_fd}"))/"tools/core_successor_launcher.py"
    _need(Path(__file__).resolve(strict=True) == self_path.resolve(strict=True),
          "not executing the pinned launcher source")
    runtime=Path("/usr/bin/python3").resolve(strict=True)
    info=runtime.stat()
    _need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode&0o022
          and _sha(runtime.read_bytes()) == pins.interpreter_sha256, "installed interpreter pin differs")
    account=pwd.getpwuid(pins.worker_uid)
    _need(account.pw_gid==pins.worker_gid and Path(account.pw_dir).resolve(strict=True)==Path(account.pw_dir),
          "reviewed worker login identity drift")
    env={"HOME":account.pw_dir,"USER":account.pw_name,"PATH":"/usr/bin:/bin",
         "LANG":"C.UTF-8","GH_PROMPT_DISABLED":"1"}
    _verify_queue_readback(before(), bound, clock())
    request_sha256 = _sha(gate.raw({"action":"exact-first-quality-only", "approval":pins.approval_sha256,
                                   "escrow":pins.escrow_sha256, "scope":bound}))
    _need(worker_provider_pins.worker_sha256==files["tools/strix_pilot.py"],
          "private activation belongs to another reviewed package")
    parent,peer=gate.channel_pair()
    scope=bound["scope"]
    job_key=_sha(gate.raw({"scope":scope,"job":bound["job_id"]}))
    claim_name=f"consumed-{job_key}.json"
    try:
        os.stat(claim_name, dir_fd=claims, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        raise LaunchRefused("exact job already spent; preserve existing claim")
    with parent,peer:
        def private_readback():
            return handoff.root_activation_bytes(
                activation_path,worker_provider_pins,expected_request=request_sha256,
            )
        private_record=private_readback()
        authority_fd=handoff._make_sealed(private_record)
        try:
            argv=[str(runtime),"-I","-B","-S",f"/proc/self/fd/{closure_fd}/{_ENTRY}",
                  str(peer.fileno()),str(closure_fd),str(authority_fd)]
            child=subprocess.Popen(
                argv,stdin=subprocess.PIPE,cwd="/",env=env,
                user=pins.worker_uid,group=pins.worker_gid,extra_groups=list(pins.worker_groups),
                pass_fds=(peer.fileno(),closure_fd,authority_fd),
            )
        finally:
            os.close(authority_fd)
        peer.close()
        try:
            try:
                child.stdin.write(gate.raw({"request_sha256":request_sha256,"scope":bound}))
            finally:
                child.stdin.close()

            def mark():
                _need(approved_bytes()==initial and private_readback()==private_record,
                      "sealed approval or private activation drift before claim")
                verify_closed_tree(closure_fd,files,identity=pins.closure_identity)
                _verify_queue_readback(before(),bound,clock())
                # Reconfirm actual child ownership after expensive readbacks.
                locks=Path("/proc/locks").read_text()
                _need(all(tuple(gate.manager_identity(path)) == identity
                          and _kernel_holds_mode(child.pid,identity,mode,locks)
                          for path,identity,mode in (
                              (pins.custody_path,pins.custody_identity,pins.custody_mode),
                              (pins.manager_path,pins.manager_identity,pins.manager_mode),
                          )),
                      "worker lost an operational lock before durable claim")
                return escrow._publish(claims,claim_name,{
                    "kind":"durable-single-core-successor-claim","generation":4,
                    "request_sha256":request_sha256, "scope":scope, "job_id":bound["job_id"],
                },**opts)

            claim=_kernel_handoff(parent,pins,pid=child.pid,request_sha256=request_sha256,mark=mark)
        except BaseException:
            parent.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                # No implicit mutation or retry. The audited worker/guest
                # lifetime and external reconciliation own any uncertainty.
                raise LaunchRefused("worker exit uncertain; preserve state and reconcile") from None
            raise
        finally:
            parent.close()
        try:
            code=child.wait(timeout=1500)
        except subprocess.TimeoutExpired:
            raise LaunchRefused("worker lifespan exceeded; preserve state and reconcile") from None
        _need(code == 0, "worker did not complete cleanly; preserve claim, no retry")
    terminal=_terminal(after(),bound,claim)
    locks=Path("/proc/locks").read_text()
    _need(not any(_kernel_holds_mode(child.pid,identity,mode,locks)
                  for identity in (pins.custody_identity,pins.manager_identity)
                  for mode in ("READ", "WRITE")),
          "worker lock lifetime did not terminate")
    return terminal
