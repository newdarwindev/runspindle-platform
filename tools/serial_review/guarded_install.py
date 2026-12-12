"""Single-use ordinary installer. Only a verified in-process operator can supply bindings."""
import ctypes
from contextvars import ContextVar
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import stat
import sys
from typing import Callable

if __package__:
    from . import install_review as check
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import install_review as check

OLD, NEW, POLICY = check.OLD, check.NEW, check.POLICY
canonical, sha, require = check.canonical, check.sha, check.require


@dataclass(frozen=True)
class Operator:
    """Supplied by an independently verified bootstrap, never CLI or environment."""
    state: object
    rollback: bytes
    candidate: bytes
    baseline: str
    signature: bytes
    install_pin: Callable
    fence: Callable
    observations: Callable
    view: Callable


@dataclass(frozen=True)
class View:
    """Fresh independent readback from the canonical, isolated service view."""
    revision: str
    clean: bool
    paths: dict
    lock: Path
    receipt: Path


_revalidate = ContextVar("installation_check", default=None)


@dataclass(frozen=True)
class _Quiescent:
    original: Callable

    def __call__(self):
        if self.original() is not True:
            return False
        validate = _revalidate.get()
        if validate is not None:
            validate()
        return True


def bind(readers):
    """Extend the native pre-publication and witness checks without replacing them."""
    require(callable(readers.quiescent) and not isinstance(readers.quiescent, _Quiescent),
            "invalid reader binding")
    return replace(readers, quiescent=_Quiescent(readers.quiescent))


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _exchange(pair):
    """Linux atomic exchange only. Never emulate with sequential renames."""
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    fd = os.open(pair, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if rename(fd, b"current", fd, b"standby", 2) != 0:  # RENAME_EXCHANGE
            raise OSError(ctypes.get_errno(), "configuration exchange failed")
        os.fsync(fd)
    finally:
        os.close(fd)


def _directory(path, m):
    path.mkdir(mode=0o700)
    os.chown(path, m.owner_uid, m.group_gid, follow_symlinks=False)
    path.chmod(0o750)


def _write(path, raw, m):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o400)
    try:
        os.fchown(fd, m.owner_uid, m.group_gid)
        os.fchmod(fd, 0o440)
        require(os.write(fd, raw) == len(raw), "incomplete source copy")
        os.fsync(fd)
    finally:
        os.close(fd)
    m.seal_file(path, m.owner_uid, mode=0o440)
    with path.open("rb") as stream:
        os.fsync(stream.fileno())


def _copy(root, files, m):
    dirs = sorted({root / d for name in files for d in Path(name).parents})
    for directory in dirs:
        _directory(directory, m)
    for name, raw in files.items():
        _write(root / name, raw, m)
    for directory in reversed(dirs):
        _sync(directory)


def _leaf(path, raw, m):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_gid == m.group_gid
            and info.st_uid == m.owner_uid and stat.S_IMODE(info.st_mode) == 0o440
            and info.st_size == len(raw) and m.immutable_file(path, m.owner_uid, mode=0o440)
            and path.read_bytes() == raw, "unsealed or changed release leaf")


def _tree(root, files, m, generation):
    dirs = {root / d for name in files for d in Path(name).parents}
    expected = dirs | {root / name for name in files}
    for directory in sorted(dirs):
        generation.directory_identity(m, directory)
        require(set(directory.iterdir()) == {p for p in expected if p.parent == directory},
                "partial or extra release")
    for name, raw in files.items():
        _leaf(root / name, raw, m)


def _policies(policy, old, new, generation):
    sources = policy["source_participants"].copy()
    for name, leaf in (("dispatcher", "service/tools/strix_pilot.py"),
                       ("ordinary_generation", "support/tools/runner_fleet/ordinary_generation.py"),
                       ("state", "support/tools/runner_fleet/state.py")):
        sources[name] = sha(old[leaf])
    previous = canonical(policy | {"source_participants": sources})
    require(sha(previous) == generation._original_policy(policy), "wrong predecessor policy")
    old[POLICY], new[POLICY] = previous, canonical(policy)


def _read_view(operator, selected, files, role, receipt):
    # The operator resolves real canonical paths independently, with no expected
    # paths passed in. A copy with equal bytes is insufficient after staging.
    view = operator.view()
    m = operator.state.image_maintenance
    require(type(view) is View and view.clean is True and view.revision ==
            (check.SUPPORT if role == NEW else check.PRIOR)
            and type(view.paths) is dict and view.paths.keys() == files.keys()
            and view.lock.resolve(strict=True) == view.lock
            and view.receipt.resolve(strict=True) == view.receipt
            and view.lock.samefile(m.lock_path) and view.receipt.samefile(receipt),
            "split canonical configuration")
    for name, raw in files.items():
        path = view.paths[name]
        require(path.resolve(strict=True) == path and path.is_file()
                and path.stat().st_size == len(raw) and path.read_bytes() == raw
                and (selected is None or path.samefile(selected / name)),
                "wrong canonical view or revision")


def _observe(op, pins, root, files, generation, receipt):
    state = op.state
    m = generation._exclusive(state)
    proof = op.observations()
    survey = check.survey.compare(proof, pins, op.baseline)
    row = json.loads(proof)["first"]
    policy = m.held_policy()
    lock = sha(canonical(policy["lock_identity"]))
    _, raw = generation._bundle_file(m, receipt, read=True)
    original = json.loads(raw)
    manager = state.directory / "manager.lock"
    info = manager.lstat()
    require(row["ledger_identity"] == generation.PROTECTED.ledger()
            and row["manager_identity"] == sha(canonical([str(manager), info.st_dev, info.st_ino]))
            and row["lock_identity"] == lock and row["original_receipt"] == sha(raw)
            and row["original_policy"] == sha(files[OLD][POLICY])
            and row["manifest"] == original["manifest_sha256"]
            and row["legacy_boundary"] == sha(canonical(original["legacy_boundary"]))
            and m.policy_path.read_bytes() == files[NEW][POLICY]
            and canonical(m._policy()) == files[NEW][POLICY], "custody mismatch")
    with state.transaction():
        rows = state.all_resources()
        require(not state.active() and generation.PROTECTED.quiescent() is True, "not fenced idle")
        generation._check_idle(m, rows, original["legacy_boundary"],
                               generation.paths(m.lock_path.parent, generation.A5)[0])
        claims = [list(r) for r in state.db.execute("SELECT key,value FROM control ORDER BY key")]
        require(row["claims"] == sha(canonical(claims)), "control ledger changed")
        ledger = sha("\n".join(state.db.iterdump()).encode())
    return dict(root=sha(canonical(generation.directory_identity(m, root))),
                fence=op.fence(), record=generation.PROTECTED.approved()[3], lock=lock,
                receipt=sha(raw), prior_policy=sha(files[OLD][POLICY]),
                next_policy=sha(files[NEW][POLICY]), ledger=ledger, survey=survey,
                installer=check.code_digest())


def execute(action, operator):
    require(type(operator) is Operator and action in check.STEPS, "unconfigured installer")
    from runner_fleet import ordinary_generation as g, image_maintenance as maintenance
    from runner_fleet.state import State
    from tools.core_custody_epoch4 import core_retry_signatures_v2 as signatures

    state = operator.state
    require(type(state) is State and type(g.PROTECTED) is g.Protected
            and type(g.PROTECTED.quiescent) is _Quiescent and _revalidate.get() is None
            and not state.db.in_transaction and getattr(state, "_serial_owner", None) is None,
            "unbound native operator")
    old, prior = check.sources(operator.rollback, OLD)
    new, successor = check.sources(operator.candidate, NEW)
    pins = check.pins(prior, successor)
    for name, module in (("ordinary_generation", g), ("image_maintenance", maintenance),
                         ("state", sys.modules[State.__module__])):
        require(Path(module.__file__).read_bytes() == new[f"support/tools/runner_fleet/{name}.py"],
                "unreviewed native module")
    require(Path(signatures.__file__).read_bytes() ==
            new["service/tools/core_custody_epoch4/core_retry_signatures_v2.py"], "wrong verifier")
    m = state.image_maintenance
    root = m.trusted_root / "ordinary-a5-install"
    pair, pending, once = root / "pair", root / "pending", root / "switch.once"
    image, _, receipt = g.paths(m.lock_path.parent, g.A5)
    before, source, after, target = check.STEPS[action]
    files = {OLD: old, NEW: new}
    with m.locked(exclusive=True, participant="state"):
        # The native advance operation takes manager itself. Keep exclusive
        # custody continuously, without ever nesting manager acquisitions.
        g._check_ledger(state)
        _policies(m.held_policy(), old, new, g)
        approved = g.PROTECTED.approved()
        require(approved[:3] == (NEW, check.SUPPORT, pins["candidate_writers"])
                and check.digest(operator.fence()), "wrong release or missing durable fence")
        marker = canonical(dict(record=approved[3], candidate=NEW, rollback=OLD))
        baseline = observed = None

        def ticket(challenge):
            pin = operator.install_pin()
            require(type(pin) is signatures.Pin and pin.public_key not in
                    (g.PROTECTED.pin().public_key, g.PROTECTED.release_pin().public_key)
                    and approved == g.PROTECTED.approved(), "independent installation authority required")
            signatures.verify_release(pin, challenge, operator.signature, g.PROTECTED.now())
            return pin

        def authorize():
            nonlocal baseline, observed
            observed = _observe(operator, pins, root, files, g, receipt)
            challenge = check.request(action, observed)
            pin = ticket(challenge)
            if baseline is None:
                baseline = (challenge, pin)
            require(baseline == (challenge, pin), "protected observation changed")

        def inventory(role, switched, empty=False):
            g.directory_identity(m, root)
            expected = set() if empty else {pair}
            if switched:
                expected.add(once)
                _leaf(once, marker, m)
            require(set(root.iterdir()) == expected, "partial or replayed installation")
            if not empty:
                g.directory_identity(m, pair)
                require(set(pair.iterdir()) == {pair / "current", pair / "standby"}, "split pair")
                _tree(pair / "current", files[role], m, g)
                _tree(pair / "standby", files[OLD if role == NEW else NEW], m, g)
            _read_view(operator, None if empty else pair / "current", files[role], role, receipt)

        def verify(role, switched, empty=False):
            inventory(role, switched, empty)
            authorize()

        with state.lock(exclusive_image_maintenance=True):
            g._bundle(m, image, g.A5, "retiring" if action == "rollback" else before)
            verify(source, source == NEW, empty=action == "stage")
            if action == "stage":
                _directory(pending, m)
                for role, name in ((OLD, "current"), (NEW, "standby")):
                    _copy(pending / name, files[role], m)
                    _tree(pending / name, files[role], m, g)
                _sync(pending)
                authorize()
                maintenance._rename_noreplace(pending, pair)
                _sync(root)
                verify(OLD, False)
            elif action == "cutover":
                _write(once, marker, m)
                _sync(root)
                verify(OLD, True)
                _exchange(pair)
                verify(NEW, True)
        if action in ("stage", "cutover", "rollback"):
            def fresh():
                # Called inside native advance, including between the two durable
                # appends. Never enter a second lock or transaction here.
                role = OLD if action == "stage" else NEW
                inventory(role, role == NEW)
                g._check_ledger(state)
                require(sha("\n".join(state.db.iterdump()).encode()) == observed["ledger"],
                        "ledger changed during publication")
                require(check.survey.compare(operator.observations(), pins, operator.baseline)
                        == observed["survey"] and check.code_digest() == observed["installer"]
                        and operator.fence() == observed["fence"] and ticket(baseline[0]) == baseline[1],
                        "lost installation authority")

            token = _revalidate.set(fresh)
            try:
                g.advance(state, {"stage": "stage", "cutover": "activate", "rollback": "retire"}[action])
            finally:
                _revalidate.reset(token)
        with state.lock(exclusive_image_maintenance=True):
            g._bundle(m, image, g.A5, after)
            if source == NEW:
                verify(NEW, True)
                _exchange(pair)
            verify(target, action != "stage")
        return dict(phase=after, configuration=target, observation=baseline[0])


def main(argv, operator=None):
    try:
        require(len(argv) == 1, "one action required")
        result = execute(argv[0], operator)
    except Exception:
        print('{"confirmed":false,"keep_fenced":true}')
        return 2
    print(canonical(result | dict(confirmed=True, keep_fenced=True)).decode(), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
