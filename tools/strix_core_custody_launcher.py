"""One-shot exact Core launch entry point; never a watcher or arbitrary command.

There is intentionally no CLI or automatic activation. A separate reviewed
root-controlled service wrapper must load the pinned modules and supply the
independent activation digest and exact request. Not installed by this file.
"""
from hashlib import sha256
import importlib
import os
from pathlib import Path
import sys

from tools import strix_pilot as worker

V1_TOOLS = Path("/opt/runspindle-fleet/tools")
V1_MODULE = "runner_fleet.custody_coexistence"


def exact_core_request(args, *, attempt, head_sha):
    route = getattr(args, "route", None)
    worker.require_serial_core_transition(
        args, route, smoke=getattr(args, "smoke", None), expanded=False,
        prepared=False, compact=False,
    )
    return {"repository": route.repository, "workflow_id": route.workflow_id, "id": args.job_id,
            "run_id": args.run_id, "attempt": attempt, "head_sha": head_sha}


def prepare_exact(bootstrap, maintenance, args, *, activation_sha256, attempt,
                  head_sha, worker_source, candidate_source):
    """Layout injection only for non-live tests; caller supplies trusted modules."""
    requested = exact_core_request(args, attempt=attempt, head_sha=head_sha)
    candidate = bootstrap.prepare_candidate(
        maintenance, activation_sha256, executing_dispatcher=worker_source, v2_root=candidate_source,
    )
    module = worker.custody_gate_module(candidate.gate)
    with maintenance.locked(exclusive=False, participant="state"):
        selection = maintenance.lock_path.parent / "dispatcher-transition-v2" / "selection.json"
        _, raw = bootstrap.v1_generation._bundle_file(maintenance, selection, read=True)
        if sha256(raw).hexdigest() != candidate.gate.expected_selector_sha256:
            raise worker.RoutingError("reviewed Core selector changed")
        payload = module.parse(raw, "selected_core_scope_format")
        module.require_scoped_job(payload["job_cohort"], requested)
    return candidate


def launch_exact_core(args, *, activation_sha256, attempt, head_sha):
    """Call only from a reviewed launcher with a fixed, independent root pin."""
    # Reject unrelated jobs before imports, GitHub, or ledger checks.
    exact_core_request(args, attempt=attempt, head_sha=head_sha)
    # No user-controlled PYTHONPATH or alternate backend may choose this path.
    installed = V1_TOOLS / "runner_fleet/custody_coexistence.py"
    if installed.resolve(strict=True) != installed:
        raise worker.RoutingError("custody bootstrap aliases are forbidden")
    # The wrapper must already have created a minimal interpreter search
    # path; reject a previously bound conflicting package before import.
    bound = sys.modules.get("runner_fleet")
    if bound is not None and tuple(getattr(bound, "__path__", ())) != (str(installed.parent),):
        raise worker.RoutingError("legacy package is already loaded from another source")
    sys.path.insert(0, str(V1_TOOLS))
    try:
        bootstrap = importlib.import_module(V1_MODULE)
        if Path(bootstrap.__file__) != installed:
            raise worker.RoutingError("custody bootstrap did not come from the protected source")
        maintenance = bootstrap.v1_custody.ImageMaintenance.production()
        if maintenance.test_only:
            raise worker.RoutingError("disposable backend cannot launch Core")
        source = Path(os.path.abspath(worker.__file__))
        candidate = prepare_exact(
            bootstrap, maintenance, args, activation_sha256=activation_sha256, attempt=attempt,
            head_sha=head_sha, worker_source=source, candidate_source=bootstrap.PRODUCTION_V2_ROOT,
        )
        return worker.run(args, core_transition=candidate)
    finally:
        sys.path.remove(str(V1_TOOLS))


def launch_explicit_v1(trusted_legacy_entrypoint, args):
    """Use a distinct, already reviewed original entrypoint, never on v2 failure."""
    if trusted_legacy_entrypoint is worker.run:
        raise worker.RoutingError("rollback requires the original trusted dispatcher entry point")
    return trusted_legacy_entrypoint(args)
