"""Source-only bootstrap for a separately pinned v2 custody package.

Install this exact bootstrap alongside (not over) the v1 package. A reviewed
launcher must pass the independent fixed activation digest; no CLI, implicit
activation, fallback, or mutation of v1 imports is offered here.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
from types import ModuleType
from importlib.machinery import ModuleSpec

from . import image_maintenance as v1_custody, ordinary_generation as v1_generation

V2 = "_runspindle_reviewed_custody_v2"
MODULES = ("custody_transition", "custody_transition_gate", "state")
PRODUCTION_FLEET = Path("/opt/runspindle-fleet/tools/runner_fleet")
PRODUCTION_V2_ROOT = Path("/opt/runspindle-fleet/custody-v2-epoch3")
PRODUCTION_LEDGER = Path("/home/standard/.local/state/runspindle-fleet")
LIVE_V1 = Path("/home/standard/Projects/runspindle-platform-root-validation-image-20261209/tools/strix_pilot.py")
V1_SNAPSHOT = Path("/opt/runspindle-fleet/core-auth2-one-job/v1-attested-strix_pilot.py")
LIVE_V1_SHA256 = "00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c"
ACTIVATION_NAME = "active-core-transition.json"
SHA = re.compile("[0-9a-f]{64}")


class BootstrapRefused(ValueError):
    """No candidate authority was issued."""


def need(ok, reason):
    if not ok:
        raise BootstrapRefused(reason)


def digest(value):
    return type(value) is str and SHA.fullmatch(value) is not None


def read_exact(maintenance, path, expected):
    need(digest(expected), "unreviewed_digest")
    need(path.is_absolute() and path.resolve(strict=True) == path, "source_alias")
    v1_custody._trusted_parent(path.parent, maintenance.trusted_root if maintenance.test_only else Path("/"),
                              maintenance.owner_uid,
                              include_ancestors=not maintenance.test_only)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_uid == maintenance.owner_uid
             and info.st_nlink == 1 and not info.st_mode & 0o022 and v1_custody._acl_free(path),
             "source_not_root_controlled")
        data = stream.read(1_048_577)
        need(0 < len(data) <= 1_048_576 and sha256(data).hexdigest() == expected,
             "source_digest_mismatch")
        need(v1_custody._stamp(info) == v1_custody._stamp(os.fstat(stream.fileno()))
             == v1_custody._stamp(path.lstat()), "source_changed_during_read")
    return data


def verify_current_v1(live, snapshot, expected):
    """Cross-check the actual original source, never import or execute it.

    A protected snapshot attests bytes only. The unchanged live coordinator
    still owns/executes the original; a snapshot cannot hide live drift.
    """
    need(live.is_absolute() and live.resolve(strict=True) == live and live != snapshot,
         "legacy_live_alias")
    fd = os.open(live, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "legacy_live_type")
        data = stream.read(1_048_577)
        need(0 < len(data) <= 1_048_576 and sha256(data).hexdigest() == expected,
             "legacy_live_dispatcher_drift")
        need(v1_custody._stamp(info) == v1_custody._stamp(os.fstat(stream.fileno()))
             == v1_custody._stamp(live.lstat()), "legacy_live_dispatcher_changed_during_read")
    return data


@dataclass(frozen=True)
class CoexistingCandidate:
    state_class: type
    gate: object
    maintenance: object
    ledger: Path

    def open_state(self, directory):
        directory = Path(directory)
        need(directory == self.ledger and directory.resolve(strict=True) == directory,
             "ledger_not_reviewed")
        candidate = self.state_class(directory)
        candidate.image_maintenance = self.maintenance
        candidate.ordinary_custody_transition = self.gate
        return candidate


def prepare_candidate(maintenance, pinned_activation, *, executing_dispatcher, v2_root=PRODUCTION_V2_ROOT):
    """Read both closures. Missing/wrong activation rejects before state opens."""
    need(type(maintenance) is v1_custody.ImageMaintenance, "v1_backend_not_exact")
    if not maintenance.test_only:
        need(maintenance.owner_uid == 0 and v2_root == PRODUCTION_V2_ROOT
             and Path(v1_custody.__file__).resolve().parent == PRODUCTION_FLEET,
             "wrong_production_source_roots")
    scope_file = v2_root / ACTIVATION_NAME
    raw = read_exact(maintenance, scope_file, pinned_activation)
    need(not scope_file.lstat().st_mode & 0o222, "activation_writeable")
    if not maintenance.test_only:
        need(v1_custody.ImageMaintenance.immutable_file(scope_file, 0, mode=0o440),
             "activation_not_sealed")
    data = json.loads(raw)
    need(type(data) is dict and raw == v1_generation.canonical(data) and set(data) == {
        "version", "selector_sha256", "legacy_policy_sha256", "dispatcher",
        "dispatcher_sha256", "legacy_dispatcher", "ledger", "modules"
    } and type(data["version"]) is int and data["version"] == 2, "activation_format")
    need(digest(data["selector_sha256"]) and isinstance(data["modules"], dict)
         and set(data["modules"]) == set(MODULES), "activation_incomplete")
    legacy_root = Path(v1_custody.__file__).resolve().parent
    need(v2_root.is_absolute() and v2_root.resolve(strict=True) == v2_root
         and v2_root != legacy_root and not v2_root.is_relative_to(legacy_root),
         "candidate_not_separate")
    ledger = Path(data["ledger"])
    need(ledger.is_absolute() and ledger.resolve(strict=True) == ledger and ledger.is_dir(),
         "ledger_location_changed")
    if not maintenance.test_only:
        need(ledger == PRODUCTION_LEDGER, "ledger_outside_fleet")
    dispatcher = Path(data["dispatcher"])
    need(Path(executing_dispatcher) == dispatcher, "executing_dispatcher_not_reviewed")
    read_exact(maintenance, dispatcher, data["dispatcher_sha256"])
    sources = {mod: (v2_root / (mod + ".py"), data["modules"][mod]) for mod in MODULES}
    checked = {mod: read_exact(maintenance, *args) for mod, args in sources.items()}
    with maintenance.locked(exclusive=False, participant="state"):
        selection = maintenance.lock_path.parent / "dispatcher-transition-epoch3"
        v1_custody._trusted_parent(selection, maintenance.trusted_root, maintenance.owner_uid,
                                  include_ancestors=not maintenance.test_only)
        _, selected = v1_generation._bundle_file(maintenance, selection / "selection.json", read=True)
        need(sha256(selected).hexdigest() == data["selector_sha256"], "selector_drift")
        need(json.loads(selected).get("epoch") == 3, "not_the_epoch3_namespace")
        legacy = maintenance.held_policy()
        need(sha256(v1_generation.canonical(legacy)).hexdigest() == data["legacy_policy_sha256"],
             "legacy_policy_drift")
        need(legacy["source_participants"]["dispatcher"] != data["dispatcher_sha256"],
             "not_a_separate_dispatcher")
        predecessor = legacy["source_participants"]["dispatcher"]
        snapshot = Path(data["legacy_dispatcher"])
        confirmed = read_exact(maintenance, snapshot, predecessor)
        if not maintenance.test_only:
            need(snapshot == V1_SNAPSHOT and predecessor == LIVE_V1_SHA256
                 and v1_custody.ImageMaintenance.immutable_file(snapshot, 0, mode=0o440),
                 "legacy_attestation_copy_not_reviewed")
            need(verify_current_v1(LIVE_V1, snapshot, predecessor) == confirmed,
                 "legacy_snapshot_mismatch")
        for participant, location in v1_custody.SOURCE_PARTICIPANTS.items():
            # Validate the original v1 package's actual file paths, not copies
            # hosted in the candidate namespace.
            source = Path(os.path.abspath(legacy_root / location))
            read_exact(maintenance, source, legacy["source_participants"][participant])
        old_modules = {m.__name__: m for m in (v1_custody, v1_generation)}
        need(all(sys.modules.get(name) is mod for name, mod in old_modules.items()),
             "legacy_module_origin_changed")

        # Give the candidate a distinct, closed module namespace. Reuse the
        # genuine v1 implementations (not shims) so the same lock owner and
        # held-policy state are observed by both gates.
        aliases = {V2: ModuleType(V2), f"{V2}.image_maintenance": v1_custody,
                   f"{V2}.ordinary_generation": v1_generation}
        aliases[V2].__path__ = []
        names = set(aliases) | {f"{V2}.{m}" for m in MODULES}
        need(not names.intersection(sys.modules), "candidate_namespace_in_use")
        sys.modules.update(aliases)
        try:
            for mod in MODULES:
                name = f"{V2}.{mod}"
                path = sources[mod][0]
                candidate = ModuleType(name)
                candidate.__file__ = str(path)
                candidate.__package__ = V2
                candidate.__spec__ = ModuleSpec(name, loader=None, origin=str(path))
                sys.modules[name] = candidate
                exec(compile(checked[mod], str(path), "exec", dont_inherit=True), candidate.__dict__)
            gate_type = sys.modules[f"{V2}.custody_transition_gate"].TransitionGate
            state_type = sys.modules[f"{V2}.state"].State
            need(all(sys.modules.get(name) is mod for name, mod in old_modules.items()),
                 "candidate_replaced_legacy_module")
        except BaseException:
            for name in names:
                sys.modules.pop(name, None)
            raise
    return CoexistingCandidate(
        state_type, gate_type(dispatcher, sources["state"][0], data["selector_sha256"]), maintenance, ledger,
    )
