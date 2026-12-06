"""Read-only admission deferral for a dedicated image-preparation reservation."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import re

PREPARATION_JOB = -2
PREPARATION_REPOSITORY = "runspindle-platform"
_PREPARATION_PHASES = frozenset({"reserved", "starting", "isolated", "uncertain"})


@dataclass(frozen=True)
class PreparationHold:
    resource_id: str
    slot: int
    phase: str


class PreparationDeferral:
    """One in-memory notice per observed hold; never probes or releases a slot."""

    def __init__(self) -> None:
        self._last: PreparationHold | None = None

    def poll(
        self,
        active: Callable[[], Sequence[Mapping[str, object]]],
        report: Callable[[PreparationHold], None],
    ) -> PreparationHold | None:
        occupied = active()
        candidates = [
            row
            for row in occupied
            if row["repository"] == PREPARATION_REPOSITORY
            and row["requested_job"] == PREPARATION_JOB
        ]
        if not candidates:
            self._last = None
            return None
        if len(occupied) != 1:
            raise ValueError("image preparation cannot share fleet reservations")
        resource_id, slot, phase = (
            candidates[0]["id"],
            candidates[0]["slot"],
            candidates[0]["phase"],
        )
        if (
            not isinstance(resource_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", resource_id)
            or type(slot) is not int
            or slot != 0
            or not isinstance(phase, str)
            or phase not in _PREPARATION_PHASES
        ):
            raise ValueError("malformed image preparation reservation")
        hold = PreparationHold(resource_id, slot, phase)
        if hold != self._last:
            report(hold)
            self._last = hold
        return hold
