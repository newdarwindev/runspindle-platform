#!/usr/bin/env python3
"""Root-owned fixed-scope Strix helper. Install under /opt, never run from guest storage.

Only fixed fleet slots and fleet-owned units/interfaces are accepted. No caller
supplied paths, shell fragments, QEMU flags or service names cross this boundary.
"""

import fcntl
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path("/var/lib/runspindle-fleet")
CODE = Path("/opt/runspindle-fleet")
MIXED_SLOT_FLAG = Path("/etc/runspindle-fleet/enable-four-mixed-slots")
THIRD_SLOT_FLAG = Path("/etc/runspindle-fleet/enable-third-ordinary-slot")


def enabled(path: Path) -> bool:
    try:
        flag = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(flag.st_mode) or flag.st_uid != 0 or flag.st_mode & 0o022:
        raise RuntimeError("Unsafe fleet enablement file")
    return True


def configured_slots() -> tuple[int, ...]:
    if enabled(MIXED_SLOT_FLAG):
        if enabled(THIRD_SLOT_FLAG):
            raise RuntimeError("Conflicting ordinary and mixed fleet profiles")
        return (0, 1, 2, 3)
    return (0, 1, 2) if enabled(THIRD_SLOT_FLAG) else (0, 1)


def existing_slots() -> tuple[int, ...]:
    return tuple(slot for slot in range(4) if (ROOT / "slots" / str(slot)).is_dir())


def run(
    *argv: str, check: bool = True, **kwargs: Any
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, check=check, text=True, capture_output=True, timeout=60, **kwargs
    )


def unit(slot: int) -> str:
    return f"runspindle-vm-{slot}.service"


def network() -> None:
    slots = configured_slots()
    if len(slots) == 4 and any(
        observe(slot).get("ActiveState") not in ("inactive", "failed") for slot in slots
    ):
        raise RuntimeError("Mixed fleet networking changes require all guests to stop")
    interfaces = ", ".join(f'"rsvm{slot}"' for slot in slots)
    rules = [
        "table inet runspindle_fleet {",
        "chain input { type filter hook input priority -20; policy accept;",
    ]
    for slot in slots:
        interface = f"rsvm{slot}"
        subnet = f"10.231.{slot}"
        # These are dedicated fleet TAPs, never bridge existing infrastructure.
        if run("ip", "link", "show", interface, check=False).returncode:
            run(
                "ip",
                "tuntap",
                "add",
                "dev",
                interface,
                "mode",
                "tap",
                "user",
                f"runspindle-vm{slot}",
            )
        else:
            link = json.loads(run("ip", "-j", "-d", "link", "show", interface).stdout)[
                0
            ]
            if link.get("linkinfo", {}).get("info_kind") != "tun":
                raise RuntimeError(
                    "Fleet interface name occupied by unrelated resource"
                )
        run("ip", "addr", "replace", f"{subnet}.1/30", "dev", interface)
        run("ip", "link", "set", interface, "up")
        rules += [
            f'iifname "{interface}" meta nfproto ipv6 drop',
            f'iifname "{interface}" ip saddr != {subnet}.2 drop',
            f'iifname "{interface}" ct state established,related accept',
            f'iifname "{interface}" ip daddr {subnet}.1 tcp dport 3128 accept',
            f'iifname "{interface}" counter drop',
        ]
    rules += [
        "}",
        "chain forward { type filter hook forward priority -20; policy accept;",
        f'iifname {{ {interfaces} }} counter drop',
        f'oifname {{ {interfaces} }} counter drop',
        "}",
        "}",
    ]
    exists = (
        run("nft", "list", "table", "inet", "runspindle_fleet", check=False).returncode
        == 0
    )
    script = (
        ("delete table inet runspindle_fleet\n" if exists else "")
        + "\n".join(rules)
        + "\n"
    )
    run("nft", "-f", "-", input=script)
    # Reachable synthetic LAN namespace, outside both guest subnets. A host-side
    # reachability probe distinguishes filtering from a nonexistent canary.
    if run("ip", "netns", "list").stdout.find("runspindle-canary") < 0:
        run("ip", "netns", "add", "runspindle-canary")
        run("ip", "link", "add", "rscan0", "type", "veth", "peer", "name", "rscan1")
        run("ip", "link", "set", "rscan1", "netns", "runspindle-canary")
        run("ip", "addr", "add", "198.18.231.1/30", "dev", "rscan0")
        run("ip", "link", "set", "rscan0", "up")
        run(
            "ip",
            "-n",
            "runspindle-canary",
            "addr",
            "add",
            "198.18.231.2/30",
            "dev",
            "rscan1",
        )
        run("ip", "-n", "runspindle-canary", "link", "set", "rscan1", "up")
        run("ip", "-n", "runspindle-canary", "link", "set", "lo", "up")
        run(
            "ip",
            "-n",
            "runspindle-canary",
            "route",
            "add",
            "default",
            "via",
            "198.18.231.1",
        )
    for slot in slots:
        run("systemctl", "start", f"runspindle-proxy-{slot}.service")
    run(
        "systemctl",
        "start",
        "runspindle-host-canary.service",
        "runspindle-lan-canary.service",
    )


def expected_network_table() -> str:
    """Exact stateless numeric nft rendering; formatting differences fail closed."""
    slots = configured_slots()
    interfaces = ", ".join(f'"rsvm{slot}"' for slot in slots)
    lines = [
        "table inet runspindle_fleet {",
        "chain input {",
        "type filter hook input priority -20; policy accept;",
    ]
    for slot in slots:
        name, subnet = f"rsvm{slot}", f"10.231.{slot}"
        lines.extend(
            [
                f'iifname "{name}" meta nfproto 10 drop',
                f'iifname "{name}" ip saddr != {subnet}.2 drop',
                f'iifname "{name}" ct state 0x2,0x4 accept',
                f'iifname "{name}" ip daddr {subnet}.1 tcp dport 3128 accept',
                f'iifname "{name}" counter drop',
            ]
        )
    lines.extend(
        [
            "}",
            "chain forward {",
            "type filter hook forward priority -20; policy accept;",
            f"iifname {{ {interfaces} }} counter drop",
            f"oifname {{ {interfaces} }} counter drop",
            "}",
            "}",
        ]
    )
    return " ".join(lines)


def verify_network() -> dict[str, str]:
    """Observe only; never repair settings or start services on a job's behalf.

    This is a preflight, not an atomic host-security attestation. Installed code,
    proxy configuration and existing per-guest isolation probes remain required.
    """
    slots = configured_slots()
    table = run("nft", "-s", "-nn", "list", "table", "inet", "runspindle_fleet").stdout
    if " ".join(table.split()) != expected_network_table():
        raise RuntimeError("Fleet firewall differs; explicit provisioning required")

    def interface(name: str, address: str, namespace: bool = False) -> dict[str, Any]:
        prefix = (
            ("ip", "-j", "-n", "runspindle-canary", "-d")
            if namespace
            else ("ip", "-j", "-d")
        )
        rows = json.loads(run(*prefix, "addr", "show", "dev", name).stdout)
        if (
            not isinstance(rows, list)
            or len(rows) != 1
            or not isinstance(rows[0], dict)
        ):
            raise RuntimeError("Unexpected network interface inventory")
        row = rows[0]
        addresses = row.get("addr_info", [])
        ipv4 = [a for a in addresses if a.get("family") == "inet"]
        if (
            row.get("ifname") != name
            or "UP" not in row.get("flags", [])
            or "master" in row
            or len(ipv4) != 1
            or ipv4[0].get("local") != address
            or ipv4[0].get("prefixlen") != 30
            or ipv4[0].get("scope") != "global"
            or any(
                a.get("family") != "inet"
                and not (a.get("family") == "inet6" and a.get("scope") == "link")
                for a in addresses
            )
        ):
            raise RuntimeError("Fleet interface differs")
        return row

    for slot in slots:
        row = interface(f"rsvm{slot}", f"10.231.{slot}.1")
        link = row.get("linkinfo", {})
        data = link.get("info_data", {})
        if (
            link.get("info_kind") != "tun"
            or data.get("type") != "tap"
            or data.get("user") != f"runspindle-vm{slot}"
            or data.get("persist") is not True
            or data.get("multi_queue") is not False
        ):
            raise RuntimeError("Fleet TAP ownership differs")
    host = interface("rscan0", "198.18.231.1")
    peer = interface("rscan1", "198.18.231.2", True)
    if (
        host.get("linkinfo", {}).get("info_kind") != "veth"
        or peer.get("linkinfo", {}).get("info_kind") != "veth"
        or type(host.get("ifindex")) is not int
        or type(peer.get("ifindex")) is not int
        or host.get("link_index") != peer["ifindex"]
        or peer.get("link_index") != host["ifindex"]
    ):
        raise RuntimeError("Canary peer identity differs")
    routes = json.loads(
        run("ip", "-j", "-n", "runspindle-canary", "route", "show").stdout
    )
    if routes != [
        {"dst": "default", "gateway": "198.18.231.1", "dev": "rscan1", "flags": []},
        {
            "dst": "198.18.231.0/30",
            "dev": "rscan1",
            "protocol": "kernel",
            "scope": "link",
            "prefsrc": "198.18.231.2",
            "flags": [],
        },
    ]:
        raise RuntimeError("Canary routes differ")
    services = [f"runspindle-proxy-{slot}.service" for slot in slots]
    services += ["runspindle-host-canary.service", "runspindle-lan-canary.service"]
    for service in services:
        if run("systemctl", "is-active", service).stdout.strip() != "active":
            raise RuntimeError("Fleet network service inactive")
    return {"status": "verified", "network_changed": "false"}


# Both the local helper and dispatcher use the same host monotonic clock.
STOP_OBSERVATION_WINDOW_NS = 5_000_000_000


def observe(slot: int) -> dict[str, Any]:
    started = time.monotonic_ns()
    result = run(
        "systemctl", "show", "--all", unit(slot),
        "--property=Id,LoadState,ActiveState,SubState,MainPID,ExecMainStatus,ControlGroup,MemoryPeak,CPUUsageNSec",
        check=False,
    )
    fields: dict[str, Any] = {}
    clean = True
    for line in result.stdout.splitlines():
        key, sep, value = line.partition("=")
        if not sep or not key or key in fields:
            clean = False
            continue
        fields[key] = value
    owner = ROOT / "owners" / str(slot)
    try:
        resource_id = owner.read_text().strip()
    except FileNotFoundError:
        resource_id = None
    return fields | {
        "slot": slot,
        "resource_id": resource_id,
        "unit": unit(slot),
        "observation_version": 1,
        "observation_ok": result.returncode == 0 and clean,
        "observed_start_ns": started,
        "observed_end_ns": time.monotonic_ns(),
    }


def stopped_evidence(observation, slot, identity, *, earliest_ns, now_ns, cgroup_absent):
    """Prove an explicit current, successful and resource-bound stopped observation."""
    if type(observation) is not dict or type(slot) is not int or not 0 <= slot < 4:
        return False
    if type(identity) is not str or not identity or cgroup_absent is not True:
        return False
    started = observation.get("observed_start_ns")
    ended = observation.get("observed_end_ns")
    pid = observation.get("MainPID")
    expected = unit(slot)
    return (
        observation.get("observation_ok") is True
        and type(observation.get("observation_version")) is int
        and observation["observation_version"] == 1
        and type(observation.get("slot")) is int
        and observation["slot"] == slot
        and observation.get("resource_id") == identity
        and observation.get("unit") == observation.get("Id") == expected
        and observation.get("LoadState") == "loaded"
        and observation.get("ControlGroup") in ("", f"/system.slice/{expected}")
        and observation.get("ActiveState") == "inactive"
        and observation.get("SubState") == "dead"
        and ((type(pid) is str and pid == "0") or (type(pid) is int and pid == 0))
        and all(type(value) is int for value in (earliest_ns, started, ended, now_ns))
        and 0 <= earliest_ns <= started <= ended <= now_ns
        and ended - started <= STOP_OBSERVATION_WINDOW_NS
        and now_ns - ended <= STOP_OBSERVATION_WINDOW_NS
    )


def confirmed_cgroup_absent(slot: int) -> bool:
    """Fail closed on an unavailable hierarchy, inaccessible path or present cgroup."""
    if type(slot) is not int or not 0 <= slot < 4:
        return False
    root = Path("/sys/fs/cgroup")
    parent = root / "system.slice"
    try:
        if not stat.S_ISREG((root / "cgroup.controllers").lstat().st_mode):
            return False
        if not stat.S_ISDIR(parent.lstat().st_mode):
            return False
    except OSError:
        return False
    try:
        (parent / unit(slot)).lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def start(slot: int, identity: str, *, profile="ordinary") -> None:
    slots = configured_slots()
    if (
        slot not in slots or profile not in ("ordinary", "medium", "light", "slim")
        or (profile != "ordinary" and len(slots) != 4)
        or (slot == 3 and profile not in ("light", "slim"))
    ):
        raise RuntimeError("Invalid slot or memory profile")
    ram_mib, cgroup_limit, vcpus = {
        "ordinary": ("6144", "7G", "4"),
        "medium": ("4096", "4608M", "4"),
        "light": ("2560", "3G", "2"),
        "slim": ("1792", "2304M", "2"),
    }[profile]
    directory = ROOT / "slots" / str(slot)
    serial = directory / "serial.log"
    if serial.exists() or serial.is_symlink():
        raise RuntimeError("Existing serial log retained; reconcile before boot")
    account = pwd.getpwnam(f"runspindle-vm{slot}")
    state = observe(slot)
    if state.get("ActiveState") in ("active", "activating", "deactivating"):
        raise RuntimeError("Slot already has a service; reconcile before boot")
    owners = ROOT / "owners"
    owners.mkdir(mode=0o755, exist_ok=True)
    owner = owners / str(slot)
    temporary = owners / (str(slot) + ".new")
    with temporary.open("w") as stream:
        stream.write(identity + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, owner)
    for name in ("disk.qcow2", "seed.iso"):
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("Missing or linked slot input")
        os.chown(path, account.pw_uid, account.pw_gid)
        os.chmod(path, 0o600)
    os.chown(directory, account.pw_uid, account.pw_gid)
    os.chmod(directory, 0o770)
    run(
        "systemd-run",
        "--quiet",
        "--collect",
        "--unit=" + unit(slot),
        "-p",
        "User=" + account.pw_name,
        "-p",
        "Group=runspindle-fleet",
        "-p",
        "SupplementaryGroups=kvm",
        "-p",
        "ProtectHome=yes",
        "-p",
        "ProtectSystem=strict",
        "-p",
        "PrivateTmp=yes",
        "-p",
        "NoNewPrivileges=yes",
        "-p",
        "ReadWritePaths=" + str(directory),
        "-p",
        "KillMode=control-group",
        "-p",
        "TimeoutStopSec=20",
        "-p",
        "RuntimeMaxSec=1500",
        "-p",
        f"MemoryMax={cgroup_limit}",
        "-p",
        "TasksMax=128",
        "/usr/bin/qemu-system-x86_64",
        "-name",
        f"runspindle-slot-{slot}",
        "-enable-kvm",
        "-machine",
        "q35,mem-merge=off",
        "-cpu",
        "host",
        "-smp",
        vcpus,
        "-m",
        ram_mib,
        "-nodefaults",
        "-no-user-config",
        "-display",
        "none",
        "-monitor",
        "none",
        "-chardev",
        "file,id=fleetserial,path=" + str(serial) + ",append=on",
        "-serial",
        "chardev:fleetserial",
        "-drive",
        f"file={directory}/disk.qcow2,format=qcow2,if=virtio,cache=none",
        "-drive",
        f"file={directory}/seed.iso,format=raw,media=cdrom,readonly=on",
        "-netdev",
        f"tap,id=net0,ifname=rsvm{slot},script=no,downscript=no",
        "-device",
        "virtio-net-pci,netdev=net0,mac=52:54:00:23:10:0" + str(slot),
        "-sandbox",
        "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
    )


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def prepare_original_archive(identity: str, uid: int, gid: int) -> Path:
    if not re.fullmatch("[0-9a-f]{32}", identity):
        raise RuntimeError("Invalid retention identity")
    parent = ROOT / "retained"
    if not parent.exists() and not parent.is_symlink():
        parent.mkdir(mode=0o711)
        # State initialization deliberately sets umask 077; normalize only the
        # directory just created here, never repair an existing foreign parent.
        os.chmod(parent, 0o711)
        sync_directory(parent)
        sync_directory(ROOT)
    info = parent.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or stat.S_IMODE(info.st_mode) != 0o711
        or {"system.posix_acl_access", "system.posix_acl_default"}
        & set(os.listxattr(parent))
    ):
        raise RuntimeError("Unsafe fleet retention parent; originals retained")
    archive = parent / identity
    if not archive.exists() and not archive.is_symlink():
        archive.mkdir(mode=0o700)
        os.chown(archive, uid, gid)
        sync_directory(archive)
        sync_directory(parent)
    info = archive.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or (info.st_uid, info.st_gid) != (uid, gid)
        or stat.S_IMODE(info.st_mode) != 0o700
        or {"system.posix_acl_access", "system.posix_acl_default"}
        & set(os.listxattr(archive))
    ):
        raise RuntimeError("Unsafe private original archive; originals retained")
    return archive


def stop(slot: int, identity: str) -> None:
    owner = observe(slot).get("resource_id")
    if owner != identity:
        raise RuntimeError("Resource ownership mismatch; refusing stale stop")
    run("systemctl", "stop", unit(slot))
    boundary = time.monotonic_ns()
    state = observe(slot)
    absent = confirmed_cgroup_absent(slot)
    if not stopped_evidence(
        state, slot, identity, earliest_ns=boundary,
        now_ns=time.monotonic_ns(), cgroup_absent=absent,
    ):
        raise RuntimeError("Guest service termination uncertain")
    # Ownership returns only after the entire service cgroup has stopped.
    directory = ROOT / "slots" / str(slot)
    operator = pwd.getpwnam("standard")
    prepare_original_archive(
        identity, operator.pw_uid, pwd.getpwnam(f"runspindle-vm{slot}").pw_gid
    )
    for name in ("disk.qcow2", "seed.iso", "serial.log"):
        path = directory / name
        if path.is_symlink():
            raise RuntimeError("Linked slot input retained; reconciliation required")
        elif path.exists():
            os.chown(path, operator.pw_uid, pwd.getpwnam(f"runspindle-vm{slot}").pw_gid)
            os.chmod(path, 0o600)
    os.chown(directory, operator.pw_uid, pwd.getpwnam(f"runspindle-vm{slot}").pw_gid)


def teardown() -> None:
    slots = tuple(sorted(set(configured_slots()) | set(existing_slots())))
    for slot in slots:
        if observe(slot).get("ActiveState") in ("active", "activating", "deactivating"):
            raise RuntimeError("Guest still active; refusing network teardown")
        if run("pgrep", "-u", f"runspindle-vm{slot}", check=False).returncode == 0:
            raise RuntimeError("Untracked dedicated-account process; teardown blocked")
    services = [f"runspindle-proxy-{slot}.service" for slot in slots]
    services += ["runspindle-host-canary.service", "runspindle-lan-canary.service"]
    for service in services:
        run("systemctl", "stop", service, check=False)
        Path("/etc/systemd/system", service).unlink(missing_ok=True)
    for slot in slots:
        interface = f"rsvm{slot}"
        if run("ip", "link", "show", interface, check=False).returncode == 0:
            link = json.loads(run("ip", "-j", "-d", "link", "show", interface).stdout)[
                0
            ]
            if link.get("linkinfo", {}).get("info_kind") != "tun":
                raise RuntimeError("Unexpected interface ownership")
            run("ip", "link", "delete", interface)
    run("ip", "netns", "delete", "runspindle-canary", check=False)
    run("ip", "link", "delete", "rscan0", check=False)
    run("nft", "delete", "table", "inet", "runspindle_fleet", check=False)
    run("systemctl", "daemon-reload")


def main() -> None:
    if os.geteuid() != 0:
        raise SystemExit("Requires root-owned installation")
    command = sys.argv[1]
    if command == "teardown" and len(sys.argv) == 2:
        teardown()
        print(
            json.dumps(
                {
                    "status": "removed",
                    "retained": ["logs", "images", "dedicated account identities"],
                }
            )
        )
        return
    if command == "verify-network" and len(sys.argv) == 2:
        print(json.dumps(verify_network()))
        return
    if command == "network" and len(sys.argv) == 2:
        network()
        print(json.dumps({"status": "applied"}))
        return
    enabled = {str(slot) for slot in configured_slots()}
    existing = enabled | {str(slot) for slot in existing_slots()}
    if command == "observe" and len(sys.argv) == 3 and sys.argv[2] in existing:
        print(json.dumps(observe(int(sys.argv[2]))))
        return
    if (
        command not in ("start", "start-light", "start-medium", "start-slim", "stop")
        or len(sys.argv) != 4
        or sys.argv[2] not in (existing if command == "stop" else enabled)
        or not re.fullmatch("[0-9a-f]{32}", sys.argv[3])
    ):
        raise SystemExit("Unsupported fixed-scope operation")
    slot = int(sys.argv[2])
    if command == "start":
        start(slot, sys.argv[3])
    elif command == "start-light":
        start(slot, sys.argv[3], profile="light")
    elif command == "start-slim":
        start(slot, sys.argv[3], profile="slim")
    elif command == "start-medium":
        start(slot, sys.argv[3], profile="medium")
    elif command == "stop":
        stop(slot, sys.argv[3])
    print(json.dumps(observe(slot)))


if __name__ == "__main__":
    descriptor = os.open(
        "/run/lock/runspindle-fleet.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(descriptor, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        main()
