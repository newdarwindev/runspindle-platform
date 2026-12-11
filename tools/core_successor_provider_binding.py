"""Read-only, unregistered binding of the additive provider and audited State."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys

from tools import core_successor_gate_abi as abi
from tools import strix_core_one_job as provenance
from tools import strix_manager_claim as gate
from tools import strix_pilot as historical_worker


class ProviderRefused(ValueError):
    """Detached E4 activation, provider or predecessor provenance changed."""


def _need(ok, reason):
    if not ok:
        raise ProviderRefused(reason)


@dataclass(frozen=True)
class DetachedProviderPins:
    activation_sha256: str
    namespace_name: str
    previous_selector_sha256: str
    new_selector_sha256: str
    launch_approval_sha256: str
    request_sha256: str
    worker_sha256: str
    state_sha256: str
    approved_job_id: int


@dataclass(frozen=True)
class VersionedCandidate:
    """Existing State is only opened by the audited worker after external release."""

    state_class: type
    gate: object
    maintenance: object
    ledger: Path

    def open_state(self, directory):
        path = Path(directory)
        _need(path == self.ledger and path.resolve(strict=True) == path, "ledger identity changed")
        candidate = self.state_class(path)
        candidate.image_maintenance = self.maintenance
        candidate.ordinary_custody_transition = self.gate
        return candidate


def _activation(pins, payload):
    _need(type(pins) is DetachedProviderPins and pins.namespace_name=="core-successor-epoch4"
          and all(gate.pin(h) for h in (
              pins.activation_sha256,pins.previous_selector_sha256,pins.new_selector_sha256,
              pins.launch_approval_sha256,pins.request_sha256,pins.worker_sha256,pins.state_sha256,
          )) and pins.previous_selector_sha256!=pins.new_selector_sha256
          and type(pins.approved_job_id) is int and pins.approved_job_id>0
          and sha256(payload).hexdigest()==pins.activation_sha256,"independent E4 activation pins missing")
    parsed=json.loads(payload)
    wanted={
        "kind":"external-core-successor-versioned-binding","generation":4,
        "old_provenance_selector_sha256":pins.previous_selector_sha256,
        "new_selector_sha256":pins.new_selector_sha256,
        "launch_approval_sha256":pins.launch_approval_sha256,"request_sha256":pins.request_sha256,
        "worker_sha256":pins.worker_sha256,"state_sha256":pins.state_sha256,
        "first_quality_job_id":pins.approved_job_id,
    }
    _need(type(parsed) is dict and "ledger" in parsed,"versioned binding incomplete")
    ledger=parsed["ledger"]
    _need(type(ledger) is str and Path(ledger).is_absolute() and payload==gate.raw(parsed)
          and gate.raw(parsed)==gate.raw(wanted | {"ledger":ledger}),"wrong actual additive binding")
    return Path(ledger)


def _activation_path(activation_path,pins):
    _need(type(pins) is DetachedProviderPins and isinstance(activation_path,Path)
          and activation_path.name=="worker-activation.json"
          and activation_path.parent.name==pins.namespace_name,
          "wrong externally located E4 activation")
    return activation_path


def bind_e4_provider(activation_path,pins,provider,maintenance,immutable_readback):
    """Root can inspect an unregistered binding; reduced worker uses authenticated fd."""
    activation_path=_activation_path(activation_path,pins)
    raw=provenance.read_pin(activation_path,pins.activation_sha256,immutable=True)
    return _bind_activation_bytes(raw,pins,provider,maintenance,immutable_readback)


def bind_worker_handoff(channel,authority_fd,expected_request,provider,maintenance,immutable_readback):
    """The reduced worker does not traverse the parent root's private directory."""
    from tools import core_successor_activation_handoff as wire
    pins,raw=wire.receive_reviewed_activation(channel,authority_fd,expected_request=expected_request)
    return _bind_activation_bytes(raw,pins,provider,maintenance,immutable_readback)


def _bind_activation_bytes(raw,pins,provider,maintenance,immutable_readback):
    _need(callable(immutable_readback),"no immutable selector readback")
    ledger=_activation(pins,raw)
    _need(ledger.is_dir() and ledger.resolve(strict=True)==ledger,"reviewed ledger path not exact")
    _need(getattr(provider,"__name__",None)==abi._ABI+".custody_transition_gate"
          and sys.modules.get(provider.__name__) is provider
          and type(provider.AUTHORITY_GENERATION) is int and provider.AUTHORITY_GENERATION==4
          and provider.AUTHORITY_NAMESPACE=="dispatcher-transition-epoch4"
          and type(maintenance) is provider.ImageMaintenance and not maintenance.test_only,
          "not the closed production E4 provider / original v1 maintenance backend")
    state_module=sys.modules.get(abi._ABI+".state")
    _need(state_module is not None and type(state_module.State) is type
          and state_module.State.__module__==state_module.__name__,"closed State type unavailable")
    dispatcher=Path(historical_worker.__file__).resolve(strict=True)
    state_source=Path(state_module.__file__).resolve(strict=True)
    provenance.read_pin(dispatcher,pins.worker_sha256,immutable=True)
    provenance.read_pin(state_source,pins.state_sha256,immutable=True)
    with maintenance.locked(exclusive=False,participant="state"):
        snapshot=immutable_readback()
        _need(type(snapshot) is dict and set(snapshot)=={"e3","e4"}
              and all(type(raw) is bytes for raw in snapshot.values())
              and sha256(snapshot["e3"]).hexdigest()==pins.previous_selector_sha256
              and sha256(snapshot["e4"]).hexdigest()==pins.new_selector_sha256,
              "actual immutable predecessor/successor selector readback differs")
        old,new=json.loads(snapshot["e3"]),json.loads(snapshot["e4"])
        _need(type(old["epoch"]) is int and old["epoch"]==3
              and type(new["epoch"]) is int and new["epoch"]==4
              and new["predecessor_selector_sha256"]==pins.previous_selector_sha256
              and new["launch_approval_sha256"]==pins.launch_approval_sha256
              and gate.raw(new["job_cohort"]["job_ids"])==gate.raw([pins.approved_job_id]),
              "E4 selector does not carry exact independently reviewed launch scope")
    candidate=provider.TransitionGate(dispatcher,state_source,pins.new_selector_sha256,
                                     pins.previous_selector_sha256,pins.launch_approval_sha256,
                                     pins.request_sha256,pins.approved_job_id)
    _need(historical_worker.custody_gate_module(candidate) is provider,"worker ABI type does not match")
    return VersionedCandidate(state_module.State,candidate,maintenance,ledger)
