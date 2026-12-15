"""Isolated entry for a published root-owned release. No provider or path arguments."""

from pathlib import Path
import fcntl
import json
import os
import sys

BASE = Path(__file__).resolve().parents[2]
SUPPORT = Path("/opt/runspindle-fleet/tools")


def inspect(package, *, staged=False):
    from runner_fleet.image_maintenance import ImageMaintenance, sha256_file
    from runner_fleet.stage_image import ReadOnlyStagingLedger
    from tools.runner_fleet.custody_transition import verify_worker_transition, verify_reservation_transition
    from tools.strix_ordinary import release as rel, cohort, supervisor
    from tools import strix_pilot as pilot

    rel.require(rel.STATE.stat().st_uid == os.geteuid(), "wrong service identity")
    if "network_predecessor" in package or "sizing_predecessor" in package:
        budget, reserve = supervisor.capacity(package, staged=staged)
    else:
        budget, reserve = supervisor.capacity()
    ledger = ReadOnlyStagingLedger(rel.STATE)
    ledger.image_maintenance = ImageMaintenance.production()
    image = pilot.ROOT_VALIDATION_IMAGE
    spec = package["core"]
    if "pool" in package:
        from tools.strix_ordinary.pool_transition import (
            verify_worker_transition,
            verify_reservation_transition,
        )
    identity = dict(
        id=spec["previous"]["quality"]["id"],
        run_id=spec["run"],
        attempt=1,
        workflow_id=spec["workflow_id"],
        head_sha=spec["head"],
    )
    # Use a real historical tuple as an inert input to the two custody validators.
    # There is no admission request, lock upgrade, claim or write.
    with ledger.image_maintenance.locked(exclusive=False, participant="state"):
        with (rel.STATE / "manager.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            rel.require(all(r["phase"] == "destroyed" for r in ledger.all_resources()), "unreleased resource")
            rel.require(sha256_file(image) == rel.IMAGE, "full image digest mismatch")
            manifest = json.loads(pilot.read_trusted_validation_manifest(pilot.ROOT_VALIDATION_MANIFEST))
            rel.require(
                all(manifest[k] == v for k, v in package["pins"].items())
                and manifest["candidate_path"] == str(image),
                "manifest pin drift",
            )
            args = (ledger, package, image, rel.IMAGE, identity)
            proof = verify_worker_transition(*rel.transition_facts(*args))
            verify_reservation_transition(proof, *rel.transition_facts(*args))
            rel.require(not list((image.parent.parent.parent.parent / "slots/0").iterdir()), "slot changed")
    routes = pilot.load_routes(rel.ROUTES)
    (route,) = [r for r in routes if r.repository == cohort.CORE]
    if "pool" in package:
        from contextlib import closing
        import sqlite3
        from tools.strix_ordinary import pool_schedule

        with closing(sqlite3.connect((rel.STATE / "fleet.sqlite").as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row

            class ReadOnly:
                def get(self, key):
                    row = db.execute("SELECT value FROM control WHERE key=?", (key,)).fetchone()
                    return json.loads(row[0]) if row else None

            state = ReadOnly()
            state.db = db
            records = pool_schedule.bound_serial(state, package)
            prior = dict(ceiling=pool_schedule.ceiling(state, package), checked=[])
            for rec in records:
                (exact,) = [
                    r for r in routes if r.repository == rec["repo"] and pilot.is_shared_validation_route(r)
                ]
                current, ready, completed = cohort.reconcile(
                    pilot.api, exact, rec["run"], package, terminal=True
                )
                rel.require(
                    current.sha == rec["head"]
                    and current.attempt == rec["attempt"]
                    and not ready
                    and completed == rec["jobs"],
                    "serialized evidence changed",
                )
                prior["checked"].append((rec["run"], len(completed)))
    elif package.get("interrupted"):
        current, ready, completed = cohort.reconcile(pilot.api, route, spec["run"], package)
        rel.require(
            current.attempt == spec["attempt"]
            and current.sha == spec["head"]
            and current.workflow_blob == spec["workflow"]
            and ready,
            "no pending authorized attempt",
        )
        prior = dict(
            run=current.run_id,
            attempt=current.attempt,
            ready=len(ready),
            completed=len(completed),
            first=ready[0]["id"],
        )
    else:
        prior = cohort.core_preflight(pilot.api, route, spec, pilot.GitHubRejected)
    print(
        json.dumps(
            {
                "custody": True,
                "predecessor": prior,
                "capacity": budget,
                "reserve": reserve,
                "mutations": False,
                "routes": len(routes),
            }
        ),
        flush=True,
    )


def main(args):
    if (
        not sys.flags.isolated
        or not sys.dont_write_bytecode
        or args
        not in (
            ["watch"],
            ["--inspect"],
            ["--check"],
            ["--staged-inspect"],
        )
    ):
        raise SystemExit("approved isolated serial service entry only")
    os.umask(0o077)
    os.environ["PATH"] = "/usr/bin:/bin"
    sys.path[:0] = [str(BASE), str(SUPPORT)]
    from tools.strix_ordinary import release as rel

    staged = rel.RUNTIME / (BASE.name + ".staged.json") if args == ["--staged-inspect"] else None
    package = rel.verify(startup=True, staged=staged)
    from tools import runner_fleet as direct

    rel.require(list(direct.__path__) == [str(BASE / "tools/runner_fleet")], "wrong direct import")
    direct.__path__.append(str(SUPPORT / "runner_fleet"))
    from tools.strix_ordinary import ordinary_archive_wire, supervisor, proof
    from tools import strix_pilot as pilot
    from runner_fleet import state

    rel.require(
        Path(state.__file__) == SUPPORT / "runner_fleet/state.py"
        and Path(pilot.__file__) == BASE / "tools/strix_pilot.py",
        "wrong execution entry",
    )
    for name, module in tuple(sys.modules.items()):
        if not name.startswith(("runner_fleet.", "tools.")):
            continue
        path = Path(module.__file__)
        rel.require(
            str(path) in package["support"]
            or (path.is_relative_to(BASE) and str(path.relative_to(BASE)) in package["files"]),
            "unmeasured import " + name,
        )
    ordinary_archive_wire.wire(
        pilot, lambda rid: ordinary_archive_wire.privileged_receipt(rid, proof.CHECKER_SHA)
    )
    if args == ["--check"]:
        if "pool" in package:
            from tools.strix_ordinary.pool_admission import host

            rel.require(
                host("verify-network") == dict(status="verified", network_changed="false"),
                "worker topology not ready",
            )
        print(json.dumps(dict(release=package["release"], startup=True)))
    elif args == ["watch"]:
        supervisor.watch(package)
    else:
        inspect(package, staged=staged is not None)


if __name__ == "__main__":
    main(sys.argv[1:])
