

# Included in the fingerprinted generation reader. No bootstrap or repair path.
from contextlib import contextmanager
from dataclasses import dataclass
import threading

_PHASES = ("original", "staged", "active", "retired")
_ROOTS = ("ordinary-a5-selector", "ordinary-a5-witness")


@dataclass(frozen=True)
class Protected:
    """Independently provisioned callbacks. No job, path or environment discovery."""
    approved: Any
    identity: Any
    ledger: Any
    pin: Any
    release_pin: Any
    now: Any
    envelope: Any
    release_signature: Any
    measure: Any
    quiescent: Any


def _domain(m):
    _need(type(PROTECTED) is Protected and type(m) is ImageMaintenance and m.test_only is False,
          "existing a5 transition unavailable")
    m.held_policy()
    roots = [directory_identity(m, m.trusted_root / name) for name in _ROOTS]
    _need(roots[0][:2] != roots[1][:2], "aliased witness")
    ledger = PROTECTED.ledger()
    _need(type(ledger) is str and DIGEST.fullmatch(ledger), "missing ledger pin")
    identity = dict(root=str(m.trusted_root), directories=roots, ledger=ledger)
    domain = _sha(canonical(identity))
    _need(PROTECTED.identity() == domain, "untrusted selector identity")
    return domain


def _marker(domain, record, index):
    return canonical(dict(kind="ordinary-a5-checkpoint-v1", domain=domain,
                          sequence=index, phase=_PHASES[index], record=record))


def _history(m, name, domain, record):
    root = m.trusted_root / name
    entries = sorted(os.listdir(root))
    _need(1 <= len(entries) <= len(_PHASES)
          and entries == sorted(_PHASES[:len(entries)]),
          "ambiguous selector history")
    for i, phase in enumerate(_PHASES[:len(entries)]):
        _, raw = _bundle_file(m, root / phase, read=True)
        _need(raw == _marker(domain, record, i), "selector record mismatch")
    return len(entries) - 1


def _selection(m):
    domain = _domain(m)
    record = PROTECTED.approved()[3]
    left, right = (_history(m, name, domain, record) for name in _ROOTS)
    _need(left == right and _domain(m) == domain, "ambiguous selector publication")
    return _PHASES[left], record if left else None


def _append(m, name, domain, record, index):
    root = m.trusted_root / name
    marker = root / _PHASES[index]
    raw = _marker(domain, record, index)
    directory = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        _need(_domain(m) == domain and os.path.samestat(os.fstat(directory), root.lstat()),
              "selector directory changed")
        fd = os.open(marker.name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY,
                     0o400, dir_fd=directory)
        try:
            os.fchown(fd, m.owner_uid, m.group_gid)
            os.fchmod(fd, 0o440)
            _need(os.write(fd, raw) == len(raw), "partial selector write")
            os.fsync(fd)
        finally:
            os.close(fd)
        m.seal_file(marker, m.owner_uid, mode=0o440)
        fd = os.open(marker.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(directory)
        _need(_history(m, name, domain, record) == index and _domain(m) == domain,
              "uncertain selector write")
    finally:
        os.close(directory)


def _check_ledger(state):
    entries = []
    for name in ("manager.lock", "fleet.sqlite"):
        path = state.directory / name
        info = path.lstat()
        _need(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode)
              and info.st_nlink == 1 and not info.st_mode & 0o022, "unsafe ledger identity")
        entries.append([str(path), info.st_dev, info.st_ino])
    _need(_sha(canonical(entries)) == PROTECTED.ledger(), "wrong ledger or manager")


def _exclusive(state):
    m = state.image_maintenance
    _need(getattr(state, "_serial_owner", None) == (os.getpid(), threading.get_ident(), m, True)
          and not state.db.in_transaction, "exclusive custody and manager required")
    _domain(m)
    _check_ledger(state)
    return m


def _publish(state, source, target):
    m = _exclusive(state)
    domain = _domain(m)
    index = _PHASES.index(target[0])
    _need(index > 0 and source[0] == _PHASES[index-1] and target[1] == PROTECTED.approved()[3]
          and _selection(m) == source, "stale selector CAS")
    # Revalidate before the first append and again before the witness commits.
    image = paths(m.lock_path.parent, A5)[0]
    phase = "retiring" if target[0] == "retired" else source[0]
    _, (release, record) = _bundle(m, image, A5, phase)
    approved = PROTECTED.approved()
    _need(record == target[1] and approved[3] == record, "changed CAS record")
    policy = m.held_policy()
    measured = (release, approved[1], _writers(policy), A5, ROLLBACK,
                _original_policy(policy), _sha(canonical(policy)))
    _append(m, _ROOTS[0], domain, record, index)
    _need(_exclusive(state) is m and PROTECTED.approved() == approved
          and PROTECTED.measure() == measured and PROTECTED.quiescent() is True
          and _history(m, _ROOTS[0], domain, record) == index
          and _history(m, _ROOTS[1], domain, record) == index-1,
          "ambiguous selector publication")
    _authorize(release, record, "retire" if phase == "retiring" else "activate")
    _append(m, _ROOTS[1], domain, record, index)
    _need(_selection(m) == target, "uncertain publication")
    _bundle(m, image, A5, target[0])


def reconcile(state):
    """Read-only decision from a newly opened State. Never repairs or advances."""
    with state.lock(exclusive_image_maintenance=True):
        m = _exclusive(state)
        phase, record = _selection(m)
        image = paths(m.lock_path.parent, A5)[0]
        with state.transaction():
            rows = state.all_resources()
            _need(not state.active() and PROTECTED.quiescent() is True, "unsettled custody")
            baseline, _ = _bundle(m, image, A5, phase)
            _check_idle(m, rows, baseline, image)
        _need(_selection(m) == (phase, record), "unstable selector")
        return phase


def _check_idle(m, rows, baseline, image):
    current = _cohorts(rows, baseline)
    m.verify_references(current, image, A5, forbid_target=False)
    _need(all(row["details"].get("image_reference_v1", {}).get("state") == "released"
              for row in current), "unreleased reference")


@contextmanager
def protected(readers):
    """Scoped binding for the verified bootstrap or independent stopped operator."""
    global PROTECTED
    _need(PROTECTED is None and type(readers) is Protected
          and all(callable(fn) for fn in vars(readers).values()), "missing or mixed protected readers")
    PROTECTED = readers
    try:
        yield
    finally:
        PROTECTED = None
