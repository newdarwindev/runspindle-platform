"""Read-only verifier for the owner-approved serial service and its predecessor."""

import hashlib
import json
import os
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

# The only mutable publication point is a root-only atomic selector.
SELECTOR = Path("/etc/runspindle-fleet/serial-release.json")
RELEASES = Path("/opt/runspindle-fleet/serial-releases")
RUNTIME = Path("/var/lib/runspindle-fleet/serial-service-v1")
SUPPORT = Path("/opt/runspindle-fleet/tools")
STATE = Path("/home/standard/.local/state/runspindle-fleet")
ROUTES = STATE / "direct-routes-platform-node24-20261216.json"
BASE = Path(__file__).resolve().parents[2]
WITNESS = BASE / "tools/strix_ordinary/witness.py"
IMAGE = "a5db32338fd6721c53e5b5078d82220c4186181a25da28b6aee726787f632cd0"
PREVIOUS = "00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c"
PREFIX = b"runspindle/strix-serial-release/v1\0"
OWNER = 329000935


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def canonical(obj):
    return (
        json.dumps(obj, separators=(",", ":"), sort_keys=True, allow_nan=False) + "\n"
    ).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def parse(data):
    obj = json.loads(data)
    require(type(obj) is dict and canonical(obj) == data, "noncanonical signed record")
    return obj


def root_path(path):
    require(
        path.is_absolute() and path.resolve(strict=True) == path, "release path alias"
    )
    for folder in path.parents:
        info = folder.lstat()
        require(
            info.st_uid == 0
            and stat.S_ISDIR(info.st_mode)
            and not info.st_mode & 0o022,
            "untrusted release directory",
        )


def read(path, *, sealed=True, maximum=4 << 20):
    root_path(path)
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        before = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(before.st_mode)
            and before.st_uid == 0
            and before.st_nlink == 1
            and not before.st_mode & (0o222 if sealed else 0o022)
            and before.st_size <= maximum,
            "untrusted release leaf",
        )
        raw = stream.read(maximum + 1)
        after = path.lstat()
        require(
            before.st_size == len(raw)
            and before.st_ino == after.st_ino
            and before.st_dev == after.st_dev
            and before.st_ctime_ns == after.st_ctime_ns,
            "release leaf changed while reading",
        )
        return raw


def ledger_identity():
    result = {}
    for name in ("manager.lock", "fleet.sqlite"):
        p = STATE / name
        s = p.lstat()
        require(
            stat.S_ISREG(s.st_mode)
            and s.st_nlink == 1
            and s.st_uid == STATE.stat().st_uid
            and not s.st_mode & 0o077
            and p.resolve(strict=True) == p,
            "invalid native ledger path",
        )
        result[name] = [s.st_dev, s.st_ino, s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)]
    return result


def verify_signature(selector, raw, signature):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    require(
        set(selector) == {"release", "public", "epoch", "digest"}
        and sha(raw) == selector["digest"],
        "unselected release",
    )
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(selector["public"])).verify(
        signature, PREFIX + raw
    )
    obj = parse(raw)
    require(
        type(obj["epoch"]) is int
        and obj["epoch"] == selector["epoch"] > 0
        and obj["release"] == selector["release"]
        and obj["host"] == "kali-strix1"
        and obj["owner"] == OWNER
        and obj["image"] == IMAGE
        and obj["legacy_dispatcher"] == PREVIOUS,
        "incorrect release scope",
    )
    if "pool" in obj:
        require(
            obj["slots"] == [0, 1, 2, 3]
            and obj["transition"]["scope"] == "strix-ordinary-pool"
            and obj["transition"]["version"] == 3,
            "incorrect pool selection",
        )
    else:
        require(obj["slots"] == [0], "incorrect serial selection")
    return obj


def verify(*, startup=False, staged=None):
    require(
        sys.flags.isolated
        and sys.dont_write_bytecode
        and socket.gethostname().split(".")[0] == "kali-strix1",
        "unqualified interpreter or host",
    )
    selector = parse(read(SELECTOR if staged is None else staged))
    require(
        BASE.parent == RELEASES and BASE.name == selector["release"],
        "wrong service generation",
    )
    raw = read(BASE / "release.json")
    obj = verify_signature(selector, raw, read(BASE / "release.sig"))
    require(
        read(RUNTIME / (selector["digest"] + ".json")) == canonical(selector),
        "release witness differs",
    )
    require(
        obj["issued"] <= time.time() and ledger_identity() == obj["ledger"],
        "time or ledger drift",
    )
    require(
        ROUTES.resolve(strict=True) == ROUTES
        and ROUTES.stat().st_uid == STATE.stat().st_uid
        and not ROUTES.stat().st_mode & 0o077
        and sha(ROUTES.read_bytes()) == obj["routes"],
        "route inventory changed",
    )
    actual = {str(p.relative_to(BASE)) for p in BASE.rglob("*") if not p.is_dir()}
    require(
        actual == set(obj["files"]) | {"release.json", "release.sig"},
        "release inventory changed",
    )
    for name, expected in obj["files"].items():
        require(sha(read(BASE / name)) == expected, "release bytes changed " + name)
    for name, expected in obj["support"].items():
        require(
            sha(read(Path(name), sealed=False)) == expected,
            "installed support changed " + name,
        )
    if "pool" in obj:
        from .pool_transition import authorized

        authorized(obj)
        for name, expected in obj["network"].items():
            require(
                sha(read(Path(name), sealed=False)) == expected,
                "network dependency changed",
            )
    require(
        sha(read(RUNTIME / obj["recovery"]["file"])) == obj["recovery"]["sha256"],
        "missing slot recovery decision",
    )
    if startup:
        for name, expected in obj["runtime"].items():
            require(
                sha(read(Path(name), sealed=False, maximum=64 << 20)) == expected,
                "dependency changed " + name,
            )
        require(
            Path(sys.executable).resolve() == Path("/usr/bin/python3").resolve(),
            "wrong runtime",
        )
        subprocess.run(
            [
                "/usr/bin/findmnt",
                "--noheadings",
                "--first-only",
                "--output",
                "TARGET",
                "--mountpoint",
                "/srv/builds",
                "--source",
                "UUID=" + obj["builds_uuid"],
            ],
            stdout=subprocess.DEVNULL,
            timeout=5,
            check=True,
        )
    return obj


def observe(*args):
    raw = subprocess.check_output(
        [
            "/usr/bin/sudo",
            "-n",
            "/usr/bin/python3",
            "-IB",
            str(WITNESS),
            *map(str, args),
        ],
        timeout=60,
    )
    return parse(raw)


def live_snapshot(package, mode, *peers):
    """Only the signed active pool can classify known local non-runner guests."""
    require(
        mode in ("idle", "peers") and (mode == "peers" or not peers),
        "invalid runtime probe",
    )
    if package and "host_guests" in package:
        result = observe("runtime", mode, *peers)
        require(
            type(result["host_guest_count"]) is int
            and 0 <= result["host_guest_count"] <= 4,
            "invalid runtime inventory",
        )
        return result
    return observe(mode, *peers)


def transition_facts(state, package, image, digest, identity):
    """Keep the V1 qualification and state verifier intact. Authenticate the successor separately."""
    from runner_fleet.image_maintenance import ImageMaintenance
    from runner_fleet.ordinary_generation import _bundle_file, paths, verify_admission
    from tools.runner_fleet.custody_transition import SCOPE, ReviewedSelection

    maintenance = state.image_maintenance
    require(
        type(maintenance) is ImageMaintenance
        and not maintenance.test_only
        and digest == IMAGE,
        "production image custody required",
    )
    policy = maintenance.held_policy()
    require(
        observe("writers") == {"writer_policy": sha(canonical(policy))},
        "writer verification changed",
    )
    verify_admission(maintenance, state.all_resources(), image, digest)
    exact, _, receipt = paths(maintenance.lock_path.parent, digest)
    require(
        image == exact and exact.resolve(strict=True) == exact, "wrong generation path"
    )
    _, raw = _bundle_file(maintenance, receipt, read=True)
    legacy = parse(raw)
    require(
        policy["source_participants"]["dispatcher"] == PREVIOUS
        and sha(canonical(policy)) == legacy["writer_policy_sha256"],
        "predecessor changed",
    )
    current = sha(read(BASE / "tools/strix_pilot.py"))
    # Native State and all writers are byte-identical. The separate reservation guard
    # is measured along with both transition readers in the signed verifier closure.
    writers = json.loads(canonical(policy))
    writers["source_participants"]["dispatcher"] = current
    verifier = sha(
        canonical({p: sha(read(BASE / p)) for p in package["verifier_files"]})
    )
    if "pool" in package:
        from . import pool_transition as pool

        require(pool.authorized(package), "wrong topology")
        topology = dict(scope=pool.SCOPE, pool=package["pool"])
    else:
        topology = dict(scope=SCOPE, serial_slots=1)
    observed = dict(
        epoch=package["epoch"],
        **topology,
        image_path=str(exact),
        predecessor=dict(
            receipt_sha256=sha(raw),
            dispatcher_sha256=PREVIOUS,
            writer_policy_sha256=sha(canonical(policy)),
        ),
        candidate=dict(
            dispatcher_sha256=current,
            verifier_sha256=verifier,
            writer_policy_sha256=sha(canonical(writers)),
        ),
        preserved={
            k: legacy[k]
            for k in (
                "image_sha256",
                "image_identity",
                "manifest_sha256",
                "manifest_identity",
                "directory_identity",
                "custody_lock",
                "legacy_boundary",
            )
        },
    )
    return (
        ReviewedSelection(**package["selection"]),
        canonical(package["transition"]),
        raw,
        observed,
        identity,
    )
