"""Opt-in closure for future versioned worker and State integration.

Nothing imports this hook from the historical or live route. It is not a
launcher and cannot issue, open, install, activate or migrate anything.
"""
from dataclasses import dataclass

from .core_retry_evidence import need
from .core_retry_gate_v1 import RetryGateV1
from .core_retry_observer_v1 import RetryObserver


@dataclass(frozen=True)
class ClosedRetryHooks:
    worker_source: RetryObserver
    reservation_source: RetryObserver

    def _gate(self):
        left, right = self.worker_source, self.reservation_source
        need(type(left) is RetryObserver and type(right) is RetryObserver
             and left is not right and left.detached_digest == right.detached_digest
             and left.read_authority != right.read_authority and left.read_github != right.read_github
             and left.read_custody != right.read_custody and left.read_teardown != right.read_teardown,
             "independently wired worker and reservation readback required")
        return RetryGateV1(worker_source=left, reservation_source=right)

    def worker_preview(self, state, job):
        maintenance = getattr(state, "image_maintenance", None)
        need(maintenance is not None and getattr(maintenance, "test_only", None) is False,
             "original protected custody backend required")
        with maintenance.locked(exclusive=False, participant="state"):
            return self._gate().worker(state, job)

    def reservation_in_state(self, state, job, proof):
        # Caller holds the original shared custody lock within State.transaction().
        maintenance = getattr(state, "image_maintenance", None)
        need(maintenance is not None and getattr(maintenance, "test_only", None) is False
             and getattr(state, "image_maintenance_mode", None) == "shared",
             "original shared custody backend required")
        return self._gate().reservation(state, job, proof)
