"""Review live fresh-guest and simultaneous peer-denial evidence."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .backend import digest
from .model import config
from .queue_capacity_review import review_capacity_overlap
from .queue_qualification import validate_qualification_plan
from .state import _validate_schema

CHECKS = (
    "host", "lan", "management", "peer", "internet", "dns",
    "no_host_mounts", "no_management_credentials", "fresh_workdir", "ipv6_disabled",
)


def review_isolation(
    plan: dict[str, Any], campaign: dict[str, Any],
    receipts: tuple[dict[str, Any], dict[str, Any]], cfg: dict[str, Any],
    state_dir: str | Path, *,
    review_capacity: Callable[..., dict[str, Any]] = review_capacity_overlap,
) -> dict[str, Any]:
    """Require raw boot probes and a peer challenge while both guests run."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        if len(receipts) != 2 or receipts[0]["resource_id"] == receipts[1]["resource_id"]:
            return blocked("Two distinct guest receipts required")
        ids = [receipt["resource_id"] for receipt in receipts]
        capacity = review_capacity(plan, campaign, receipts, cfg, state_dir)
        if (capacity.get("status") != "eligible_capacity_overlap_evidence"
                or capacity.get("resource_ids") != ids
                or capacity.get("job_ids") != [r["actual_claim"]["id"] for r in receipts]
                or capacity.get("campaign_id") != campaign["campaign_id"]
                or capacity.get("image_sha256") != plan["image_sha256"]
                or set(capacity.get("slots", [])) != {0, 1}):
            return blocked("Two-slot live job and cleanup evidence unavailable")
        state = Path(state_dir)
        for receipt in receipts:
            identity = receipt["resource_id"]
            path = state / "resources" / identity / "isolation.json"
            artifact = receipt.get("isolation_log")
            if (not isinstance(artifact, dict) or artifact.get("path") != str(path)
                    or path.is_symlink() or not path.is_file()
                    or path.stat().st_size > 4096
                    or digest(path) != artifact.get("sha256")):
                return blocked("Retained raw isolation probe unavailable or changed")
            raw = json.loads(path.read_text())
            observed = receipt.get("isolation")
            if (not isinstance(raw, dict) or not isinstance(observed, dict)
                    or any(raw.get(key) is not True or observed.get(key) is not True
                           for key in CHECKS)
                    or any(observed.get(key) != value for key, value in raw.items())):
                return blocked("Freshness or isolation probe differs")
        path = state / "fleet.sqlite"
        if path.is_symlink() or not path.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            proofs = []
            intervals = []
            for identity, receipt in zip(ids, receipts):
                rows = db.execute("SELECT * FROM resources WHERE id=?", (identity,)).fetchall()
                if len(rows) != 1:
                    return blocked("Guest state unavailable")
                row = rows[0]
                detail = json.loads(row["details"])
                events = db.execute("SELECT * FROM events WHERE resource=? ORDER BY id", (identity,)).fetchall()
                probe_events = [event for event in events
                                if "cross_guest_probe" in json.loads(event["details"])]
                running = [event for event in events if event["kind"] == "running"]
                cleaning = [event for event in events if event["kind"] == "cleaning"]
                if (row["phase"] != "destroyed" or row["slot"] not in (0, 1)
                        or detail.get("candidate_campaign") != campaign["campaign_id"]
                        or detail.get("candidate_sha256") != plan["image_sha256"]
                        or detail.get("isolation") != receipt.get("isolation")
                        or len(probe_events) != 1 or not running or not cleaning):
                    return blocked("Durable simultaneous probe unavailable")
                proof = json.loads(probe_events[0]["details"])["cross_guest_probe"]
                if (detail.get("cross_guest_probe") != proof
                        or receipt.get("cross_guest_probe") != proof
                        or probe_events[0]["kind"] != "running"):
                    return blocked("Peer challenge changed across records")
                proofs.append(proof)
                intervals.append((running[0]["at"], cleaning[0]["at"]))
            if [proof["slot"] for proof in proofs] != [0, 1] and [proof["slot"] for proof in proofs] != [1, 0]:
                return blocked("Peer challenge slots differ")
            if proofs[0]["at"] != proofs[1]["at"] or not all(
                start <= proof["at"] <= end
                for proof, (start, end) in zip(proofs, intervals)
            ):
                return blocked("Peer challenge did not occur during both guests")
            for index, proof in enumerate(proofs):
                peer = proofs[1 - index]
                if (proof.get("resource_id") != ids[index]
                        or proof.get("peer_resource_id") != ids[1 - index]
                        or proof.get("peer_slot") != peer["slot"]
                        or proof.get("peer_address") != f"10.231.{peer['slot']}.2"
                        or proof.get("peer_port") != 22
                        or proof.get("peer_denied") is not True
                        or proof.get("host_active") is not True
                        or proof.get("host_peer_ssh_reachable") is not True
                        or type(proof.get("host_main_pid")) is not int
                        or proof["host_main_pid"] <= 0):
                    return blocked("Live peer challenge incomplete")
    except (AttributeError, KeyError, OSError, TypeError, ValueError, sqlite3.Error):
        return blocked("Freshness and peer readback failed")
    return {
        "status": "eligible_isolation_evidence", "qualification": "not_claimed",
        "campaign_id": campaign["campaign_id"], "image_sha256": plan["image_sha256"],
        "resource_ids": ids, "job_ids": capacity["job_ids"],
        "jobs": [
            {"repository": cfg["owner"] + "/" + receipt["repository"],
             "run_id": receipt["actual_claim"]["run_id"],
             "run_attempt": receipt["actual_claim"]["run_attempt"],
             "job_id": receipt["actual_claim"]["id"]}
            for receipt in receipts
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--resource-id", action="append", required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    args = parser.parse_args()
    try:
        if len(args.resource_id) != 2 or len(set(args.resource_id)) != 2:
            raise ValueError("Two distinct resource IDs required")
        plan = json.loads(args.plan.read_text())
        validate_qualification_plan(plan, config())
        campaign = json.loads(args.campaign.read_text())
        found = [[r for r in campaign["receipts"] if r.get("resource_id") == identity]
                 for identity in args.resource_id]
        if any(len(rows) != 1 for rows in found):
            raise ValueError("Selected resource receipt unavailable")
        result = review_isolation(plan, campaign, (found[0][0], found[1][0]),
                                  config(), args.state_dir)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        result = {"status": "blocked", "qualification": "not_claimed",
                  "reason": "Isolation input unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_isolation_evidence" else 2


if __name__ == "__main__":
    raise SystemExit(main())
