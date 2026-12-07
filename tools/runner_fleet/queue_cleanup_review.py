"""Independent, read-only teardown check for a retained candidate resource."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .backend import helper
from .manager import pages
from .state import _validate_schema


def live_registrations(repository: str) -> list[dict[str, Any]]:
    return pages(f"repos/{repository}/actions/runners", "runners")


def live_slot(slot: int) -> dict[str, Any]:
    return helper("observe", slot)


def review_cleanup(
    campaign: dict[str, Any], receipt: dict[str, Any], state_dir: str | Path,
    owner: str,
    *,
    expected_campaign_status: str = "passed",
    observe_slot: Callable[[int], dict[str, Any]] = live_slot,
    registrations: Callable[[str], list[dict[str, Any]]] = live_registrations,
) -> dict[str, Any]:
    """Recheck local state, host guest and GitHub; never qualify an image."""
    blocked = lambda reason: {"status": "blocked", "qualification": "not_claimed", "reason": reason}
    try:
        identity = receipt["resource_id"]
        if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{32}", identity):
            return blocked("Invalid resource identity")
        if (expected_campaign_status not in ("passed", "blocked")
                or campaign.get("status") != expected_campaign_status
                or campaign.get("evidence_class") != "bounded_candidate_queue_observation"
                or not isinstance(campaign.get("campaign_id"), str)
                or not re.fullmatch(r"[0-9a-f]{32}", campaign["campaign_id"])):
            return blocked("Campaign did not pass")
        matches = [r for r in campaign.get("receipts", []) if r.get("resource_id") == identity]
        if len(matches) != 1 or matches[0] != receipt:
            return blocked("Resource receipt absent or ambiguous")
        repository = receipt["repository"]
        if (not isinstance(owner, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", owner)
                or not isinstance(repository, str)
                or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", repository)):
            return blocked("Invalid repository")
        image = receipt.get("candidate_sha256")
        if not isinstance(image, str) or not re.fullmatch(r"[0-9a-f]{64}", image):
            return blocked("Invalid image identity")
        runner_id, runner_name = receipt.get("registered_runner_id"), receipt.get("registered_runner_name")
        if type(runner_id) is not int or runner_id <= 0 or runner_name != "runspindle-fleet-" + identity:
            return blocked("Incomplete runner identity")
        path = Path(state_dir) / "fleet.sqlite"
        if path.is_symlink() or not path.is_file():
            return blocked("Fleet state unavailable")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            _validate_schema(db)
            rows = db.execute("SELECT * FROM resources WHERE id=?", (identity,)).fetchall()
            if len(rows) != 1:
                return blocked("Resource state absent or ambiguous")
            row = rows[0]
            details = json.loads(row["details"])
            if (
                row["repository"] != repository or row["runner_name"] != runner_name
                or row["phase"] != "destroyed" or row["slot"] not in (0, 1)
                or details.get("candidate_campaign") != campaign.get("campaign_id")
                or details.get("candidate_sha256") != image
                or details.get("runner_id") != runner_id
                or details.get("cleanup_verified") is not True
                or details.get("candidate_cleanup_stage") != "candidate_runner_removed"
                or receipt.get("phase") != "destroyed"
                or receipt.get("cleanup_verified") is not True
            ):
                return blocked("Retained state and receipt disagree")
            events = [dict(r) for r in db.execute(
                "SELECT id,kind,details FROM events WHERE resource=? ORDER BY id", (identity,)
            )]
            kinds = [event["kind"] for event in events]
            if (not kinds or kinds[0] != "reserved" or kinds[-1] != "destroyed"
                    or kinds.count("candidate_guest_destroyed") != 1
                    or kinds.count("candidate_runner_removed") != 1
                    or not any(kind == "cleaning" for kind in kinds)
                    or not (max(i for i, kind in enumerate(kinds) if kind == "cleaning") <
                            kinds.index("candidate_guest_destroyed") <
                            kinds.index("candidate_runner_removed") < len(kinds) - 1)):
                return blocked("Teardown event sequence incomplete")
            effects = details.get("candidate_cleanup_effects")
            guest = effects.get("candidate_guest_destroyed") if isinstance(effects, dict) else None
            removed = effects.get("candidate_runner_removed") if isinstance(effects, dict) else None
            if (not isinstance(guest, dict)
                    or guest.get("slot") != row["slot"]
                    or guest.get("runner_id") != runner_id
                    or guest.get("runner_name") != runner_name
                    or guest.get("slot_empty") is not True
                    or guest.get("observed_guest", {}).get("slot") != row["slot"]
                    or guest["observed_guest"].get("resource_id") is not None
                    or guest["observed_guest"].get("ActiveState") != "inactive"
                    or int(guest["observed_guest"].get("MainPID", -1)) != 0
                    or removed != {"repository": repository, "runner_id": runner_id,
                                   "runner_name": runner_name, "registration_absent": True}
                    or any(json.loads(event["details"]) != effects[event["kind"]]
                           for event in events if event["kind"] in
                           ("candidate_guest_destroyed", "candidate_runner_removed"))):
                return blocked("Durable teardown effects differ from state")
            if db.execute("SELECT count(*) FROM resources WHERE slot=? AND phase!='destroyed'", (row["slot"],)).fetchone()[0]:
                return blocked("Slot reservation still occupied")
            slot = row["slot"]
        host = observe_slot(slot)
        if host.get("slot") != slot or host.get("resource_id") is not None or host.get("ActiveState") != "inactive" or int(host.get("MainPID", 0)) != 0:
            return blocked("Guest or owner still present")
        inventory = registrations(owner + "/" + repository)
        if not isinstance(inventory, list) or any(
            type(r.get("id")) is not int or r["id"] <= 0
            or not isinstance(r.get("name"), str) or not r["name"] for r in inventory
        ):
            return blocked("Runner inventory incomplete")
        if any(r["id"] == runner_id or r["name"] == runner_name for r in inventory):
            return blocked("Runner registration still present")
    except (AttributeError, OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error):
        return blocked("Independent cleanup readback failed")
    return {
        "status": "eligible_cleanup_evidence", "qualification": "not_claimed",
        "campaign_id": campaign["campaign_id"], "resource_id": identity,
        "repository": owner + "/" + repository, "runner_id": runner_id,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--resource-id", required=True)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/state/runspindle-fleet")
    parser.add_argument("--owner", default="newdarwindev")
    args = parser.parse_args()
    try:
        campaign = json.loads(args.campaign.read_text())
        matches = [r for r in campaign["receipts"] if r.get("resource_id") == args.resource_id]
        result = review_cleanup(campaign, matches[0], args.state_dir, args.owner) if len(matches) == 1 else {"status": "blocked", "qualification": "not_claimed", "reason": "Resource receipt absent or ambiguous"}
    except (OSError, ValueError, TypeError, KeyError):
        result = {"status": "blocked", "qualification": "not_claimed", "reason": "Campaign unavailable"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "eligible_cleanup_evidence" else 2


if __name__ == "__main__":
    raise SystemExit(main())
