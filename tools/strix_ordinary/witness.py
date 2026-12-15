"""Independent root observation for each isolated VM. No unit control or log export."""

from pathlib import Path
import grp
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time

ROOT = Path("/var/lib/runspindle-fleet")
STORE = ROOT / "serial-witness-v1"
UNIT = "runspindle-vm-0.service"
BOOT = Path("/proc/sys/kernel/random/boot_id")
CG = Path("/sys/fs/cgroup/system.slice")
HEX = re.compile(r"[a-f0-9]{32}")


def require(value, reason):
    if not value:
        raise ValueError(reason)


def run(*args):
    return subprocess.check_output(args, timeout=15, text=True, env={"PATH": "/usr/bin:/bin", "LANG": "C"})


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def unit_info(name):
    props = "Id,LoadState,ActiveState,SubState,MainPID,ControlPID,InvocationID,ControlGroup,NRestarts"
    text = run("/usr/bin/systemctl", "--no-pager", "show", name, "--property=" + props)
    row = dict(line.split("=", 1) for line in text.splitlines())
    require(row.keys() == set(props.split(",")) and row["Id"] == name, "unit read incomplete")
    return row


def marker(slot):
    owner = ROOT / "owners" / str(slot)
    info = owner.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and info.st_nlink == 1
        and info.st_size == 33
        and not info.st_mode & 0o077
        and owner.resolve(strict=True) == owner,
        "untrusted slot owner",
    )
    identity = owner.read_text().strip()
    require(HEX.fullmatch(identity) and info.st_ctime_ns == owner.lstat().st_ctime_ns, "owner drift")
    return [identity, info.st_dev, info.st_ino, info.st_ctime_ns]


def absent(slot):
    name = f"runspindle-vm-{slot}.service"
    row = unit_info(name)
    require(
        row["LoadState"] in ("not-found", "loaded")
        and row["ActiveState"] == "inactive"
        and row["SubState"] == "dead"
        and row["MainPID"] == row["ControlPID"] == "0"
        and not row["ControlGroup"]
        and row["NRestarts"] == "0",
        "VM service not idle",
    )
    require(CG.is_dir(), "no cgroup visibility")
    try:
        (CG / name).lstat()
    except FileNotFoundError:
        return
    raise ValueError("VM cgroup remains")


def idle():
    return snapshot({})


def snapshot(peers, *, host_probe=None):
    """Account for every current QEMU PID and prove unused cells are empty."""
    require(
        all(type(s) is int and s in range(4) and HEX.fullmatch(x) for s, x in peers.items()),
        "peer scope changed",
    )
    before = [marker(slot) for slot in range(4)]
    live = {}
    for slot in range(4):
        if slot in peers:
            require(before[slot][0] == peers[slot], "peer owner changed")
            live[slot] = running(before[slot], slot=slot)
            continue
        absent(slot)
        path = ROOT / "slots" / str(slot)
        require(path.resolve(strict=True) == path and not list(path.iterdir()), "guest payload remains")
    accounted = {r["MainPID"] for r in live.values()}
    require(len(accounted) == len(live), "duplicate peer PID")
    external = {}
    for child in Path("/proc").iterdir():
        if child.name.isdecimal():
            if child.name in accounted:
                accounted.remove(child.name)
                continue
            try:
                name = (child / "comm").read_text().strip()
            except (FileNotFoundError, ProcessLookupError):
                continue
            if host_probe is not None and name.startswith("qemu-system-"):
                identity = host_probe(child)
                require(
                    identity[1] == child.name and identity[0] not in external and len(external) < 4,
                    "duplicate or inconsistent host VM",
                )
                external[identity[0]] = child, identity
                continue
            require(
                not name.startswith(("qemu-system", "qemu-kvm", "Runner.Listener", "Runner.Worker"))
                and name not in ("kvm", "qemu"),
                "guest or runner remains",
            )
    require(
        not accounted
        and all(host_probe(child) == identity for child, identity in external.values())
        and before == [marker(slot) for slot in range(4)]
        and all(running(before[s], slot=s) == row for s, row in live.items()),
        "owner changed",
    )
    return {
        **({"host_guest_count": len(external)} if host_probe is not None else {}),
        "owners": before,
        "boot": BOOT.read_text().strip(),
        "checked_ns": time.time_ns(),
        "active": {str(s): [int(row["MainPID"]), row["InvocationID"]] for s, row in live.items()},
    }


def journal(boot, invocation, slot=0):
    unit = f"runspindle-vm-{slot}.service"
    text = run(
        "/usr/bin/journalctl",
        "--no-pager",
        "-o",
        "json",
        "-u",
        unit,
        "_PID=1",
        "_BOOT_ID=" + boot.replace("-", ""),
        "INVOCATION_ID=" + invocation,
    )
    return [
        (r["JOB_TYPE"], r["JOB_RESULT"], int(r["__MONOTONIC_TIMESTAMP"]))
        for line in text.splitlines()
        if (r := json.loads(line)).get("JOB_TYPE") in ("start", "stop") and r.get("JOB_RESULT") is not None
    ]


def check_stop(start, now, events):
    require(
        start["phase"] == "start"
        and all(
            start[k] == now[k]
            for k in (
                "owner",
                "slot",
                "boot",
                "generation",
                "resource",
                "job",
                "attempt",
                "run",
                "reservation",
            )
        ),
        "claim changed before guest exit",
    )
    require(
        [(kind, result) for kind, result, _ in events] == [("start", "done"), ("stop", "done")]
        and events[0][2] <= start["monotonic_us"] <= events[1][2] <= now["monotonic_us"],
        "PID 1 did not confirm this invocation's clean stop",
    )


def running(owner, *, slot=0, attempts=80):
    """Type=simple can be active before exec. Never follow a PID or owner change."""
    unit = f"runspindle-vm-{slot}.service"
    identity = None
    for tick in range(attempts):
        row = unit_info(unit)
        pid = int(row["MainPID"])
        require(marker(slot) == owner, "owner changed during VM startup")
        require(
            row["ActiveState"] == "active"
            and row["SubState"] == "running"
            and row["LoadState"] == "loaded"
            and row["ControlPID"] == "0"
            and row["NRestarts"] == "0",
            "unstable VM service",
        )
        require(pid > 1 and HEX.fullmatch(row["InvocationID"]), "missing VM identity")
        if identity is None:
            identity = pid, row["InvocationID"]
        require(identity == (pid, row["InvocationID"]), "replaced VM invocation")
        require(
            row["ControlGroup"] == "/system.slice/" + unit
            and str(pid) in (CG / unit / "cgroup.procs").read_text().split(),
            "VM PID absent from designated cgroup",
        )
        if Path(f"/proc/{pid}/comm").read_text().strip().startswith("qemu-system"):
            require(
                os.readlink(f"/proc/{pid}/exe") == "/usr/bin/qemu-system-x86_64",
                "unexpected guest executable",
            )
            require(unit_info(unit) == row and marker(slot) == owner, "VM changed during observation")
            return row
        if tick + 1 < attempts:
            time.sleep(0.1)
    raise ValueError("VM executable did not become ready")


def observe(phase, resource, generation, job, attempt, run_id, reservation, slot=0):
    require(
        type(slot) is int
        and 0 <= slot < 4
        and phase in ("start", "stop")
        and HEX.fullmatch(resource)
        and HEX.fullmatch(generation)
        and all(re.fullmatch("[1-9][0-9]{0,18}", s) for s in (job, attempt, run_id, reservation)),
        "invalid observation",
    )
    owner = marker(slot)
    require(owner[0] == resource, "stale resource owner")
    result = dict(
        phase=phase,
        owner=owner,
        resource=resource,
        generation=generation,
        slot=slot,
        boot=BOOT.read_text().strip(),
        job=int(job),
        attempt=int(attempt),
        run=int(run_id),
        reservation=int(reservation),
        monotonic_us=time.monotonic_ns() // 1000,
    )
    start_path = STORE / (resource + ".start.json")
    if phase == "start":
        row = running(owner, slot=slot)
        result.update(
            invocation=row["InvocationID"], pid=int(row["MainPID"]), monotonic_us=time.monotonic_ns() // 1000
        )
    else:
        start = json.loads(start_path.read_bytes())
        absent(slot)
        for tick in range(20):
            events = journal(result["boot"], start["invocation"], slot)
            if len(events) >= 2:
                break
            if tick < 19:
                time.sleep(0.1)
        result["monotonic_us"] = time.monotonic_ns() // 1000
        check_stop(start, result, events)
        absent(slot)
        result.update(
            invocation=start["invocation"],
            pid=start["pid"],
            events=events,
            start_digest=hashlib.sha256(start_path.read_bytes()).hexdigest(),
        )
    require(marker(slot) == owner, "owner changed after observation")
    return result


def record(row):
    path = STORE / (row["resource"] + "." + row["phase"] + ".json")
    payload = canonical(row)
    info = STORE.lstat()
    require(
        STORE.resolve(strict=True) == STORE and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o750,
        "untrusted observation store",
    )
    with path.open("xb") as target:
        os.fchown(target.fileno(), 0, grp.getgrnam("runspindle-fleet").gr_gid)
        os.fchmod(target.fileno(), 0o440)
        target.write(payload)
        target.flush()
        os.fsync(target.fileno())
    run("/usr/bin/chattr", "+i", str(path))
    fd = os.open(STORE, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    require(path.read_bytes() == payload, "observation readback failed")


def main(args):
    require(os.geteuid() == 0 and sys.flags.isolated, "isolated observer required")
    os.umask(0o077)
    probe = None
    if args in (["staged-network-idle"], ["staged-sizing-idle"]):
        base = Path(__file__).resolve().parents[2]
        require(
            sys.flags.dont_write_bytecode and base.parent == Path("/opt/runspindle-fleet/serial-releases"),
            "invalid staged inspection",
        )
        sys.path[:0] = [str(base), "/opt/runspindle-fleet/tools"]
        from tools.strix_ordinary import pool_network, release
        from tools.strix_ordinary.pool_transition import verify_sizing_handoff

        package = release.verify(startup=True, staged=release.RUNTIME / (base.name + ".staged.json"))
        selected = release.read(release.SELECTOR)
        selector = release.parse(selected)
        sizing = args == ["staged-sizing-idle"]
        field = "sizing_predecessor" if sizing else "network_predecessor"
        require(
            selector["digest"] == package[field]
            and selector["release"] == package["rollback"]["previous"]
            and re.fullmatch(r"pool-[0-9]{10}-[a-f0-9]{12}", selector["release"]),
            "staged predecessor changed",
        )
        previous = release.RELEASES / selector["release"]
        incumbent = release.verify_signature(
            selector, release.read(previous / "release.json"), release.read(previous / "release.sig")
        )
        if sizing:
            verify_sizing_handoff(incumbent, package)
        else:
            pool_network.verify_handoff(incumbent, package)
        observed = pool_network.network_idle(package)
        require(release.read(release.SELECTOR) == selected, "selection changed during inspection")
        result = dict(digest=release.sha(canonical(package)), owners=observed["owners"])
        print(canonical(result).decode(), end="")
        return
    if args[:1] == ["runtime"]:
        args = args[1:]
        base = Path(__file__).resolve().parents[2]
        require(
            (args == ["idle"] or args[:1] == ["peers"])
            and sys.flags.dont_write_bytecode
            and base.parent == Path("/opt/runspindle-fleet/serial-releases"),
            "runtime observations are read-only",
        )
        sys.path[:0] = [str(base), "/opt/runspindle-fleet/tools"]
        from tools.strix_ordinary import host_inventory, release

        policy = host_inventory.contract(release.verify())

        def probe(process):
            return host_inventory.identify(policy, process)

    if args == ["idle"]:
        row = idle() if probe is None else snapshot({}, host_probe=probe)
    elif args[:1] == ["peers"]:
        require(
            len(args) <= 5 and all(re.fullmatch(r"[0-3]=[0-9a-f]{32}", s) for s in args[1:]), "peer arguments"
        )
        peers = {int(s[0]): s[2:] for s in args[1:]}
        require(len(peers) == len(args) - 1, "duplicate peer")
        row = snapshot(peers, host_probe=probe)
    elif args == ["writers"]:
        sys.path.insert(0, "/opt/runspindle-fleet/tools")
        from runner_fleet.image_maintenance import ImageMaintenance
        from runner_fleet.stage_image import verify_generation_writer_custody

        m = ImageMaintenance.production()
        with m.locked(exclusive=False, participant="state"):
            verify_generation_writer_custody(m)
            row = {"writer_policy": hashlib.sha256(canonical(m.held_policy())).hexdigest()}
    else:
        require(
            len(args) == 7 or (len(args) == 8 and args[7] in ("0", "1", "2", "3")), "one exact claim required"
        )
        row = observe(*args[:7], slot=int(args[7]) if len(args) == 8 else 0)
        record(row)
    print(canonical(row).decode(), end="")


if __name__ == "__main__":
    main(sys.argv[1:])
