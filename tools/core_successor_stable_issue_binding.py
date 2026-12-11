"""Use a genuinely authenticated stable issue decision with fresh disposable observations.

No authorizer, signature/stage writer, issue call, launch, or receipt extraction.
The trusted outer workflow authenticates the original owner action independently.
"""
from dataclasses import dataclass

from tools import core_successor_issue_operator as op


class BridgeRefused(ValueError):
    pass


def need(ok,why):
    if not ok:raise BridgeRefused(why)


@dataclass(frozen=True)
class VerifiedExternalReceiptPins:
    """Supplied only by the protected caller after it authenticates the original owner action."""
    owner_receipt_sha256: str
    original_authenticated_action_sha256: str
    stable_policy_sha256: str
    preview_context_sha256: str
    exact_quality_job_id: int


def bind_fresh_issue_wire(pins, receipt_bytes, fresh_preview, now):
    """Return legacy issuer wire fields only for that already approved stable action.

    Does not authenticate any text itself, create authority, spin up an
    operator or grant repeat use. Preserve the underlying owner receipt.
    """
    need(type(pins) is VerifiedExternalReceiptPins and all(op.valid_sha(x) for x in (
             pins.owner_receipt_sha256,pins.original_authenticated_action_sha256,
             pins.stable_policy_sha256,pins.preview_context_sha256,
         )) and type(pins.exact_quality_job_id) is int and pins.exact_quality_job_id>0
         and op.hash_bytes(receipt_bytes)==pins.owner_receipt_sha256,
         "independent authenticated owner receipt not supplied")
    record=op.parse(receipt_bytes,"version kind approved_action auth_event_sha256 context_sha256 stable_policy_sha256 "
                    "job_id owner_approved_at_unix expires_at_unix max_escrows launch_allowed")
    need(type(record["version"]) is int and record["version"]==1
         and record["kind"]=="authenticated-owner-exact-core-e4-stable-scope"
         and record["approved_action"]=="issue-one-escrow-only"
         and record["auth_event_sha256"]==pins.original_authenticated_action_sha256
         and record["context_sha256"]==pins.preview_context_sha256
         and record["stable_policy_sha256"]==pins.stable_policy_sha256
         and type(record["job_id"]) is int and record["job_id"]==pins.exact_quality_job_id
         and type(record["max_escrows"]) is int and record["max_escrows"]==1
         and record["launch_allowed"] is False
         and all(type(t) is int for t in (record["owner_approved_at_unix"],record["expires_at_unix"],now))
         and 0<record["owner_approved_at_unix"]<=now<=record["expires_at_unix"]
         and 0<record["expires_at_unix"]-record["owner_approved_at_unix"]<=900,
         "stable owner approval is expired, wrong or covers more than one issue")
    p=fresh_preview
    need(type(p) is dict and p.get("kind")=="fresh-E4-issue-preview-requires-explicit-approval"
         and all(p.get(k) is False for k in ("approved","issue_executed","execution_authority","protected_writes")),
         "wrong trusted fresh observation source")
    policy,preflight=p["policy"],p["preflight"]
    op.require_fresh(preflight,now)
    deadline=min(preflight["read_only_snapshot_unix"]+60,preflight["github_snapshot_unix"]+30)
    need(p.get("expires_at_unix")==deadline,"preview must not extend its observation expiry")
    pb,fb=op.canonical(policy),op.canonical(preflight)
    need(op.hash_bytes(pb)==p["policy_sha256"]==pins.stable_policy_sha256
         and op.hash_bytes(fb)==p["preflight_sha256"]
         and policy["preflight_policy_sha256"]==preflight["detached_policy_sha256"]==pins.preview_context_sha256
         and policy["job_id"]==preflight["next_review_job_id"]==pins.exact_quality_job_id
         and policy["job_name"]=="validation / quality"
         and policy["scope"]==preflight["scope"]
         and preflight["kind"]=="private-core-serial-preflight-no-authority"
         and preflight["live_eligible"] is False and preflight["requires_external_authorization"] is True
         and all(preflight[k]>=record["owner_approved_at_unix"] for k in (
                    "read_only_snapshot_unix","github_snapshot_unix")),
         "fresh readback predates approval or differs from approved stable action")
    # This is the existing issuer's byte format for the already-approved
    # action. Only trusted protected tooling can seal/load it or issue.
    wire=op.canonical({"kind":"external-core-successor-issue-only","generation":4,
         "job_id":policy["job_id"],"policy_sha256":p["policy_sha256"],"preflight_sha256":p["preflight_sha256"],
         "launcher_sha256":policy["source_sha256"]["launcher.py"],"issuer_sha256":policy["issuer_sha256"]})
    need(op.hash_bytes(wire)==op.expected_approval_sha(policy,preflight)==p["expected_approval_sha256_not_approval"],
         "issuer wire bytes differ")
    return {"stable_owner_receipt_sha256":pins.owner_receipt_sha256,"wire_approval_sha256":op.hash_bytes(wire),
            "policy_bytes":pb,"preflight_bytes":fb,"issuer_wire_bytes":wire,
            "execution_authority":False,"issue_executed":False,
            "must_expire_at_unix":min(deadline,record["expires_at_unix"])}
