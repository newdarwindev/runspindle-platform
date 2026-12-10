"""Child of the split-source rehearsal: no network, guest, or live paths."""
import importlib
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace as Args

# The only callers are the disposable support fixture. Every artifact is
# created under its temporary root; the test cannot choose production paths.
def main(payload):
    root = Path(payload["fixture_root"]).resolve(strict=True)
    if not root.name == "custody" or not root.parent.name.startswith("tmp"):
        raise RuntimeError("requires private disposable rehearsal layout")
    worker_path = root / "v2-source/dispatcher.py"
    spec = importlib.util.spec_from_file_location("tools.strix_pilot", worker_path)
    worker = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = worker
    spec.loader.exec_module(worker)
    from tools import strix_core_custody_launcher as launcher

    sys.path.insert(0, str(root))
    bootstrap = importlib.import_module("_legacy_custody_fixture.tools.runner_fleet.custody_coexistence")
    old = bootstrap.v1_custody.ImageMaintenance.for_test(
        root, owner_uid=root.stat().st_uid, group_gid=root.stat().st_gid,
    )
    scope = payload["scope"]
    route = Args(repository=scope["repository"], workflow_id=scope["workflow_id"])
    args = Args(lane="direct", route=route, run_id=scope["run_id"], job_id=scope["job_ids"][0])
    options = dict(activation_sha256=payload["pin"], attempt=scope["attempt"],
                   head_sha=scope["head_sha"], worker_source=worker_path, candidate_source=worker_path.parent)

    def rejects(fn, text):
        try:
            fn()
        except ValueError as error:
            if text not in str(error):
                raise
        else:
            raise RuntimeError("accepted unexpected request: " + text)

    def prepare(target=args, **updates):
        return launcher.prepare_exact(bootstrap, old, target, **(options | updates))

    rejects(lambda: prepare(Args(**(vars(args) | {"route": Args(repository="newdarwindev/runspindle",
            workflow_id=route.workflow_id)}))), "explicit serial Core")
    rejects(lambda: prepare(Args(**(vars(args) | {"batch": "fixture-batch"}))), "explicit serial Core")
    rejects(lambda: prepare(attempt=scope["attempt"] + 1), "job_outside_reviewed_scope")
    # A rejected launch loaded code but obtained no state and must not become
    # a retry inside a live process. Clear only disposable fixture aliases.
    for name in tuple(sys.modules):
        if name.startswith(bootstrap.V2):
            del sys.modules[name]
    candidate = prepare()
    old_state = importlib.import_module("_legacy_custody_fixture.tools.runner_fleet.state")
    profile = dict(smoke=None, expanded=False, prepared=False, compact=False)
    ledger = root / "ledger"
    legacy = worker.open_dispatch_state(args, route, old_state.State, ledger, None, **profile)
    try:
        if type(legacy) is not old_state.State or legacy.all_resources():
            raise RuntimeError("legacy fallback or initial fixture ledger changed")
    finally:
        legacy.db.close()
    state = worker.open_dispatch_state(args, route, old_state.State, ledger, candidate, **profile)
    try:
        server_job = {"repository": scope["repository"], "id": args.job_id,
                      "run_attempt": scope["attempt"], "head_sha": scope["head_sha"]}
        details = dict(image_path=payload["image"], image_sha256=payload["sha"],
                       run_id=args.run_id, workflow_id=route.workflow_id)
        identity = worker.custody_gate_module(candidate.gate).job_identity(
            server_job, args.run_id, route.workflow_id, route.repository,
        )
        proof = worker.require_root_image_maintenance_coordination(
            state, Path(payload["image"]), payload["sha"], identity,
        )
        with state.lock():
            row = worker.reserve_direct_job(state, server_job, details, {}, custody_proof=proof)
        if len(state.active()) != 1 or row["details"]["image_reference_v1"]["sha256"] != payload["sha"]:
            raise RuntimeError("custody reservation evidence differs")
    finally:
        state.db.close()


if __name__ == "__main__":
    main(json.loads(sys.stdin.read()))
