"""One diskless synthetic probe. No CLI, network devices, repository or runner credentials."""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
import re
import selectors
import signal
import subprocess
import time
import uuid

from .image import build, canonical, need, sha

QEMU = "/usr/bin/qemu-system-x86_64"
LIMIT = 7 * 1024**3
SECONDS = 180
SEALS = fcntl.F_SEAL_SEAL | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_WRITE


@contextmanager
def sealed(name, raw):
    fd = os.memfd_create(name, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    try:
        need(os.write(fd, raw) == len(raw), "short image write")
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, SEALS)
        need(fcntl.fcntl(fd, fcntl.F_GET_SEALS) == SEALS
             and os.pread(fd, len(raw) + 1, 0) == raw, "image readback failed")
        yield fd
    finally:
        os.close(fd)


def command(owner, kernel, initrd):
    need(re.fullmatch("[0-9a-f]{32}", owner) and kernel != initrd, "invalid guest identity")
    return [QEMU, "-no-user-config", "-nodefaults", "-machine", "pc,accel=tcg",
            "-uuid", str(uuid.UUID(hex=owner)), "-m", "512M", "-smp", "1",
            "-nic", "none", "-monitor", "none", "-display", "none", "-S",
            "-qmp", "stdio", "-serial", "file:/proc/self/fd/2",
            "-no-reboot", "-kernel", f"/proc/self/fd/{kernel}", "-initrd", f"/proc/self/fd/{initrd}",
            "-append", f"console=ttyS0 quiet panic=0 rdinit=/init strix_id={owner}"]


def readback(owner, output):
    need(len(output) <= 65536, "oversized console")
    records = [line for line in output.splitlines() if b"STRIX1" in line]
    answer = sha(("synthetic-v1:" + owner).encode())
    need(records == [f"STRIX1 {owner} {answer} lo".encode()], "missing or foreign guest result")
    return sha(output)


def lines(child, deadline):
    """Multiplex bounded QMP stdout and separate serial stderr without polling files."""
    pending = bytearray()
    serial = bytearray()
    total = 0
    with selectors.DefaultSelector() as poll:
        poll.register(child.stdout, selectors.EVENT_READ)
        poll.register(child.stderr, selectors.EVENT_READ)
        while poll.get_map():
            left = deadline - time.monotonic()
            ready = poll.select(left) if left > 0 else ()
            if not ready:
                raise TimeoutError("guest did not shut down")
            for key, _ in ready:
                chunk = os.read(key.fd, 4096)
                if not chunk:
                    poll.unregister(key.fd)
                    continue
                if key.fileobj is child.stderr:
                    serial.extend(chunk)
                    need(len(serial) <= 65536, "console limit")
                    continue
                total += len(chunk)
                need(total <= 65536, "monitor limit")
                pending.extend(chunk)
                while b"\n" in pending:
                    line, _, rest = pending.partition(b"\n")
                    pending = rest
                    yield json.loads(line)
    need(not pending, "partial monitor event")
    need(child.wait(timeout=max(0, deadline - time.monotonic())) == 0, "guest failed")
    yield bytes(serial)


def console(child, owner, deadline):
    """Only resume the verified UUID. A reset or host termination is never a poweroff."""
    phase = "hello"
    for row in lines(child, deadline):
        if type(row) is bytes:
            need(phase == "off", "missing guest poweroff")
            return row
        need(type(row) is dict and "error" not in row, "monitor error")
        if "event" in row:
            if row["event"] == "SHUTDOWN":
                need(phase == "running" and canonical(row.get("data")) ==
                     canonical(dict(guest=True, reason="guest-shutdown")), "wrong shutdown")
                phase = "off"
            else:
                need(row["event"] in ("RESUME", "STOP"), "unexpected guest event")
            continue
        if phase == "hello":
            need(type(row.get("QMP")) is dict, "missing monitor greeting")
            phase = "qmp_capabilities"
        else:
            need(row.get("id") == phase and "return" in row, "unexpected monitor reply")
            if phase == "qmp_capabilities":
                phase = "query-uuid"
            elif phase == "query-uuid":
                need(row["return"] == {"UUID": str(uuid.UUID(hex=owner))}, "foreign VM")
                phase = "cont"
            else:
                need(phase == "cont", "unexpected monitor state")
                phase = "running"
                continue
        child.stdin.write(canonical(dict(execute=phase, id=phase)))
        child.stdin.flush()
    raise ValueError("missing monitor readback")


@contextmanager
def owned(child):
    # Only a direct unreaped Popen child. Never signal by a PID from disk or by name.
    fd = None
    try:
        fd = os.pidfd_open(child.pid)
        yield
    finally:
        try:
            if child.poll() is None:
                if fd is None:
                    child.kill()  # Popen still owns this unreaped child.
                else:
                    try:
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                child.wait(timeout=5)
        finally:
            if fd is not None:
                os.close(fd)
            for stream in (child.stdin, child.stdout, child.stderr):
                if stream is not None:
                    stream.close()


def check_limits(row, owner, image):
    required = dict(owner=owner, image=image, custody=True, manager=True,
                    exclusive_slot=True, incumbent_guests=0, private_workspace=True,
                    disk_ok=True, ram_ok=True, network_off=True, bounded_scope=True,
                    memory_max=LIMIT, runtime_max=SECONDS + 10)
    need(type(row) is dict and canonical(row) == canonical(required), "unverified guest lease")


@contextmanager
def reservation(supervisor, owner):
    # A supervisor must quarantine uncertain ownership on failure, including
    # controller death. Never interpret a suppressed exception as success.
    completed = False
    try:
        with supervisor.reserve_once(owner, LIMIT, SECONDS + 10) as lease:
            try:
                yield lease
            finally:
                need(lease.empty(owner) is True, "unresolved guest resources")
            completed = True
    finally:
        need(supervisor.reconciled(owner) is True, "independent cleanup missing")
    need(completed, "interrupted probe")


def probe(supervisor, inputs):
    """Protected embedding only. Supervisor owns cross-service exclusion and crash cleanup."""
    need(os.geteuid() != 0 and supervisor is not None, "no authorized unprivileged supervisor")
    owner = uuid.uuid4().hex
    with reservation(supervisor, owner) as lease:
        expected = lease.approved_image()
        need(type(expected) is str and re.fullmatch("[0-9a-f]{64}", expected), "no approved manifest")
        check_limits(lease.observe(), owner, expected)
        kernel, initrd, manifest = build(inputs, lease.now())
        need(sha(manifest) == expected, "unapproved image")
        with ExitStack() as stack:
            fds = [stack.enter_context(sealed(owner + "-" + label, data))
                   for label, data in (("kernel", kernel), ("initrd", initrd))]
            check_limits(lease.observe(), owner, expected)
            argv = command(owner, *fds)
            deadline = time.monotonic() + SECONDS
            # Must spawn directly into the owned, externally bounded scope.
            child = lease.spawn(argv.copy(), pass_fds=tuple(fds), stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={"LC_ALL": "C"}, cwd="/", start_new_session=True)
            need(type(child) is subprocess.Popen and child.args == argv
                 and lease.owns(child.pid, owner) is True, "wrong guest scope")
            with owned(child):
                digest = readback(owner, console(child, owner, deadline))
    return dict(kind="synthetic-only", owner=owner, image=expected, console=digest, clean=True)
