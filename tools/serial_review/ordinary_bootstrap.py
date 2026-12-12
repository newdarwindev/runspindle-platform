"""Stopped ordinary operator adapter. No CLI, trust discovery or service control."""
from dataclasses import dataclass, replace
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time

from . import bootstrap_inspect as inspect
from . import guarded_install as gate

check = gate.check
require, canonical, sha = check.require, check.canonical, check.sha


@dataclass(frozen=True)
class Snapshot:
    """Single synchronous read from the authenticated independent supervisor."""
    approval: str
    unit: bytes
    unit_definition: str
    fence: str
    inhibited: bool
    witness: str
    boottime_ns: int
    unix: int


def source_digest():
    here = Path(__file__).resolve().parent
    return sha(canonical({name: sha((here / name).read_bytes())
                          for name in ("ordinary_bootstrap.py", "bootstrap_inspect.py")}))


def _scope(action, plan, approved):
    fields = {"source", "installer", "action", "unit_definition", "fence", "witness_domain",
              "ledger", "record", "baseline", "prior_policy", "next_policy", "slots", "projection"}
    require(type(plan) is dict and plan.keys() == fields and type(action) is str
            and action in check.STEPS and plan["action"] == action
            and all(check.digest(plan[k]) for k in fields - {"action"})
            and plan["source"] == source_digest()
            and plan["installer"] == inspect.INSTALLER == check.code_digest()
            and plan["prior_policy"] != plan["next_policy"]
            and sha(canonical(plan)) == approved, "unapproved bootstrap")


def _sample(s, plan, approval, now, previous, boot):
    require(type(s) is Snapshot and s.approval == approval and s.inhibited is True
            and s.fence == plan["fence"] and s.unit_definition == plan["unit_definition"]
            and inspect.decode(s.unit)["stopped"] and check.digest(s.witness),
            "unverified stopped user manager or inhibition")
    require(type(now) is int and type(s.unix) is int and 0 < s.unix <= now <= s.unix + 2
            and type(s.boottime_ns) is int and 0 < s.boottime_ns <= boot <= s.boottime_ns + 2_000_000_000
            and s.boottime_ns > previous[0] and now >= previous[1]
            and s.unix >= previous[2], "stale or replayed supervisor clock")
    return s.boottime_ns, now, s.unix


def _slots(pins, expected, sig):
    require(len(pins) == 3 and all(type(p) is sig.Pin and p.purpose == sig.RELEASE
            and type(p.signer) is str and p.signer and p.revoked is False
            and type(p.public_key) is bytes and len(p.public_key) == 32
            and sha(p.public_key) == p.fingerprint for p in pins)
            and len({p.signer for p in pins}) == len({p.fingerprint for p in pins}) == 3
            and sha(canonical([[p.signer, p.fingerprint] for p in pins])) == expected,
            "untrusted or shared signer slot")


def _private(mounts):
    require(mounts and all(b" - " in line and not any(
        tag.startswith((b"shared:", b"master:", b"propagate_from:"))
        for tag in line.split(b" - ", 1)[0].split()[6:]) for line in mounts),
        "propagating mount namespace")


def _namespace(live_fd, policy_fd, m, plan):
    # FDs are retained by the verified parent before entering the private view.
    # NS_GET_NSTYPE and CLONE_NEWNS prevent substitution of a regular file.
    require(fcntl.ioctl(live_fd, 0xb703) == 0x00020000
            and not os.path.samestat(os.fstat(live_fd), os.stat("/proc/self/ns/mnt")),
            "missing isolated mount namespace")
    _private(Path("/proc/self/mountinfo").read_bytes().splitlines())
    _policy(policy_fd, m.policy_path, plan)


def _policy(policy_fd, path, plan):
    info = os.fstat(policy_fd)
    require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 1 << 20
            and fcntl.fcntl(policy_fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY
            and path.resolve(strict=True) == path and not os.path.samestat(info, path.stat())
            and sha(os.pread(policy_fd, info.st_size + 1, 0)) == plan["prior_policy"]
            and sha(path.read_bytes()) == plan["next_policy"], "wrong private policy view")


def _witness(g, state, plan, retained):
    m = state.image_maintenance
    require(getattr(state, "_serial_owner", None) == (os.getpid(), threading.get_ident(), m, True),
            "exclusive custody and manager absent")
    g._check_ledger(state)
    domain = g._domain(m)
    require(domain == plan["witness_domain"], "foreign selector domain")
    index = g._history(m, g._ROOTS[1], domain, plan["record"])
    require(sha(g._marker(domain, plan["record"], index)) == retained,
            "independent witness differs")


def invoke(action, *, operator, readers, plan, approved, projection, snapshot, live_fd, policy_fd):
    """One operation in a verified isolated process. Exceptions always retain the fence.

    approved comes from the independent release authority. snapshot is a fresh
    synchronous supervisor read, never a caller-authored file or environment.
    """
    require(os.geteuid() == 0 and sys.flags.isolated and sys.dont_write_bytecode
            and threading.active_count() == 1 and type(operator) is gate.Operator,
            "protected isolated operator required")
    _scope(action, plan, approved)
    plan = plan.copy()
    from runner_fleet import ordinary_generation as g
    from runner_fleet.state import State
    from tools.core_custody_epoch4 import core_retry_signatures_v2 as sig

    state = operator.state
    require(type(state) is State and type(readers) is g.Protected
            and operator.baseline == plan["baseline"], "unbound native readers")
    m = state.image_maintenance
    old, new = (check.sources(raw, digest)[1] for raw, digest in
                ((operator.rollback, check.OLD), (operator.candidate, check.NEW)))
    expected = check.pins(old, new)
    require(sha(canonical(expected)) == inspect.PACKET, "wrong source pair")
    release = (check.NEW, check.SUPPORT, expected["candidate_writers"], plan["record"])
    previous = (0, 0, 0)
    pins = (readers.release_pin(), readers.pin(), operator.install_pin())
    _slots(pins, plan["slots"], sig)

    def clock():
        now = readers.now()
        require(type(now) is int and previous[1] <= now <= previous[2] + 2,
                "trusted time outside supervisor interval")
        return now

    def guard(*, locked):
        nonlocal previous
        sample = snapshot()
        now = readers.now()
        previous = _sample(sample, plan, approved, now, previous, time.clock_gettime_ns(time.CLOCK_BOOTTIME))
        require(operator.fence() == sample.fence and readers.approved() == release
                and readers.ledger() == plan["ledger"] and readers.identity() == plan["witness_domain"]
                and readers.quiescent() is True, "custody changed")
        require(pins == (readers.release_pin(), readers.pin(), operator.install_pin()),
                "signer rotation during operation")
        _namespace(live_fd, policy_fd, m, plan)
        if locked:
            _witness(g, state, plan, sample.witness)
        return sample.fence

    def observe():
        raw = operator.observations()
        check.survey.compare(raw, expected, plan["baseline"])
        row = json.loads(raw)["first"]
        require(row["unit_definition"] == plan["unit_definition"]
                and row["original_policy"] == plan["prior_policy"], "unrelated survey")
        return raw

    def view():
        selected = operator.view()
        require(type(selected) is gate.View and selected.clean is True
                and selected.revision in (check.PRIOR, check.SUPPORT), "unverified projection")
        # Both per-revision canonical maps are approved together. Paths stay
        # fixed as the native installer verifies actual leaves and inodes.
        leaves = (old if selected.revision == check.PRIOR else new)["leaves"]
        require(selected.paths.keys() == set(leaves) | {check.POLICY}
                and selected.paths[check.POLICY] != m.policy_path
                and sha(canonical(projection)) == plan["projection"]
                and {k: str(v) for k, v in selected.paths.items()} == projection[selected.revision],
                "unexpected canonical projection")
        return selected

    require(type(projection) is dict and set(projection) == {check.PRIOR, check.SUPPORT}
            and sha(canonical(projection)) == plan["projection"], "projection not approved")
    guard(locked=False)
    # The installer first probes the fence with custody alone. Subsequent
    # observations and every publication callback require manager ownership.
    checked = replace(operator, observations=observe, view=view, install_pin=lambda: pins[2],
                      fence=lambda: guard(locked=getattr(state, "_serial_owner", None) is not None))
    bound = replace(readers, quiescent=lambda: bool(guard(locked=True)),
                    release_pin=lambda: pins[0], pin=lambda: pins[1], now=clock)
    with g.protected(gate.bind(bound)):
        return gate.execute(action, checked)
