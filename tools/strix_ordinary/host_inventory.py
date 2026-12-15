"""Prove separately administered QEMU services are outside the runner pool.

Only the live coordinator may use this inventory. Image and release operations
still require an empty host. Host guests never earn fleet slots or memory credit.
"""

from pathlib import Path
import os
import pwd
import re
import stat
import subprocess

from . import release as rel
from .release import require, sha

BIN = Path("/usr/bin/qemu-system-x86_64")
GROUPS = Path("/sys/fs/cgroup")
HEX = re.compile("[a-f0-9]{64}")
UNITS = frozenset(f"sdp-{role}.service" for role in ("left", "right", "kiosk", "viewer"))
MEDIA = Path("/srv/stean-deck/state")


def contract(package):
    policy = package["host_guests"]
    user = pwd.getpwnam("standard")
    require(
        package["pool"]["continuous"]
        and set(policy) == {"version", "uid", "gid", "units"}
        and type(policy["version"]) is int
        and policy["version"] == 1
        and type(policy["uid"]) is type(policy["gid"]) is int
        and policy["uid"] == user.pw_uid == rel.STATE.stat().st_uid
        and policy["gid"] == user.pw_gid
        and user.pw_uid > 0
        and set(policy["units"]) == UNITS,
        "invalid local VM owner",
    )
    identities = set()
    for name, binding in policy["units"].items():
        require(
            set(binding) == {"argv", "unit", "files"}
            and HEX.fullmatch(binding["argv"])
            and HEX.fullmatch(binding["unit"])
            and set(binding["files"]) == {"root.qcow2", "seed.iso"},
            "unexpected non-runner unit",
        )
        for pair in binding["files"].values():
            require(
                len(pair) == 2
                and all(type(x) is int and x > 0 for x in pair)
                and tuple(pair) not in identities,
                "shared or invalid non-runner media",
            )
            identities.add(tuple(pair))
    require(
        sha(rel.read(BIN, sealed=False, maximum=64 << 20)) == package["runtime"][str(BIN)], "QEMU changed"
    )
    return policy


def unit(policy, name, pid, group):
    # Ask the user's service manager as the user. Independently require the
    # kernel cgroup, owner, executable and exact VM arguments below.
    uid = policy["uid"]
    directory = f"/run/user/{uid}"

    def query(*args):
        return subprocess.check_output(
            ["/usr/bin/systemctl", "--user", "--no-pager", *args],
            user=uid,
            group=policy["gid"],
            extra_groups=(),
            cwd="/",
            timeout=3,
            env=dict(
                PATH="/usr/bin:/bin",
                LANG="C",
                XDG_RUNTIME_DIR=directory,
                DBUS_SESSION_BUS_ADDRESS=f"unix:path={directory}/bus",
            ),
            stderr=subprocess.DEVNULL,
        )

    require(sha(query("cat", name)) == policy["units"][name]["unit"], "non-runner unit changed")
    props = "Id,LoadState,ActiveState,SubState,ControlGroup,MainPID,ControlPID,InvocationID,NeedDaemonReload"
    row = dict(x.split("=", 1) for x in query("show", name, "-p", props).decode().splitlines())
    invocation = row.pop("InvocationID")
    require(
        re.fullmatch("[a-f0-9]{32}", invocation)
        and row
        == dict(
            Id=name,
            LoadState="loaded",
            ActiveState="active",
            SubState="running",
            ControlGroup=group,
            MainPID=pid,
            ControlPID="0",
            NeedDaemonReload="no",
        ),
        "non-runner service is not stable",
    )
    return invocation


def identify(policy, process):
    """Read no guest files. Compare only public process metadata and installation pins."""
    pid = process.name
    uid = policy["uid"]
    status = dict(line.split(":", 1) for line in (process / "status").read_text().splitlines() if ":" in line)
    require(
        pid.isdecimal()
        and status["Uid"].split() == [str(uid)] * 4
        and status["Gid"].split() == [str(policy["gid"])] * 4
        and os.readlink(process / "exe") == str(BIN)
        and (process / "exe").samefile(BIN),
        "unknown QEMU process",
    )
    group = (process / "cgroup").read_text().strip()
    prefix = f"/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/"
    name = group.rsplit("/", 1)[-1]
    require(name in policy["units"] and group == "0::" + prefix + name, "unapproved VM cgroup")
    group_path = GROUPS / prefix.lstrip("/") / name
    media = MEDIA / name.removeprefix("sdp-").removesuffix(".service")
    require((group_path / "cgroup.procs").read_text().split() == [pid], "other process in VM cgroup")
    spec = policy["units"][name]
    raw = (process / "cmdline").read_bytes()
    require(
        sha(raw) == spec["argv"] and raw.endswith(b"\0") and b"runspindle" not in raw,
        "unapproved VM arguments",
    )
    argv = raw[:-1].decode().split("\0")
    require(
        argv[0] == str(BIN)
        and argv.count("-name") == 1
        and argv[argv.index("-name") + 1] + ".service" == name
        and argv.count("-drive") == 2
        and not any("tap," in arg for arg in argv),
        "unexpected VM configuration",
    )
    files = {}
    for i, arg in enumerate(argv):
        if arg != "-drive":
            continue
        field = argv[i + 1].split(",")[0]
        path = Path(field.removeprefix("file="))
        require(
            field.startswith("file=/") and path.parent == media and path.resolve(strict=True) == path,
            "non-runner drive alias",
        )
        info = path.lstat()
        require(
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == uid,
            "non-runner drive changed",
        )
        files[path.name] = [info.st_dev, info.st_ino]
    require(files == spec["files"], "non-runner media changed")
    invocation = unit(policy, name, pid, prefix + name)
    return name, pid, invocation, group_path.stat().st_ino, process.stat().st_ino
