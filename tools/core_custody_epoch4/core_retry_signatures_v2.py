"""Detached ordinary V2 signatures. No key discovery, private key storage or defaults."""
from dataclasses import dataclass
from hashlib import sha256
import json
import re

import cryptography
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .core_retry_evidence import EvidenceRejected, canonical, digest, need, positive

CRYPTOGRAPHY = "49.0.0"
RELEASE, GRANT, JOB = "release", "attempt-grant", "exact-job"
PURPOSES = (RELEASE, GRANT, JOB)
# Only issuer readers can report verified absence. None is always unavailable.
ABSENT = object()


def _sha(raw):
    return sha256(raw).hexdigest()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        need(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def document(raw, limit=16384):
    need(type(raw) is bytes and 0 < len(raw) <= limit, "missing or oversized document")
    try:
        obj = json.loads(raw.decode("ascii"), object_pairs_hook=_unique)
        need(type(obj) is dict and canonical(obj) == raw, "noncanonical document")
        return obj
    except (UnicodeError, ValueError, RecursionError, OverflowError) as exc:
        raise EvidenceRejected("invalid canonical JSON") from exc


@dataclass(frozen=True)
class Pin:
    """All fields come from independently enrolled policy, never the envelope."""
    purpose: str
    signer: str
    public_key: bytes
    fingerprint: str
    revoked: bool


def _header(pin, purpose, raw, expires, now):
    need(cryptography.__version__ == CRYPTOGRAPHY, "unreviewed Ed25519 dependency")
    need(type(pin) is Pin and purpose in PURPOSES and pin.purpose == purpose
         and type(pin.signer) is str and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", pin.signer)
         and type(pin.public_key) is bytes and len(pin.public_key) == 32
         and digest(pin.fingerprint) and _sha(pin.public_key) == pin.fingerprint
         and pin.revoked is False, "missing, revoked or mismatched signing identity")
    need(positive(now) and positive(expires) and now < expires < 2**63, "expired signature")
    return dict(version=2, algorithm="Ed25519", purpose=purpose, signer=pin.signer,
                fingerprint=pin.fingerprint, expires_unix=expires, payload_sha256=_sha(raw))


def _message(header, raw):
    return (b"strix/ordinary/v2/" + header["purpose"].encode("ascii") + b"\0"
            + canonical(header) + b"\0" + raw)


def _verify(pin, purpose, raw, detached, now, expires=None):
    envelope = document(detached, 1024)
    until = envelope.get("expires_unix")
    header = _header(pin, purpose, raw, until, now)
    signature = envelope.get("signature")
    need((expires is None or until == expires) and digest(signature, 128)
         and detached == canonical(header | {"signature": signature}),
         "detached signature scope differs")
    try:
        Ed25519PublicKey.from_public_bytes(pin.public_key).verify(
            bytes.fromhex(signature), _message(header, raw))
    except (InvalidSignature, ValueError) as exc:
        raise EvidenceRejected("invalid Ed25519 signature") from exc
    return until


def _issue(pin, purpose, raw, expires, now, sign):
    header = _header(pin, purpose, raw, expires, now)
    need(callable(sign), "issuer not provisioned")
    signature = sign(_message(header, raw))
    need(type(signature) is bytes and len(signature) == 64, "missing Ed25519 signature")
    detached = canonical(header | {"signature": signature.hex()})
    _verify(pin, purpose, raw, detached, now, expires)
    return detached


def _release(release):
    from .core_retry_v2 import BASE, FIXED, HOST
    need(digest(release), "invalid release digest")
    return canonical(dict(platform=BASE, host=HOST, image=FIXED["image"],
                          release_sha256=release, kind="ordinary-core-release-v2"))


def issue_release(pin, sign, release, expires, now):
    return _issue(pin, RELEASE, _release(release), expires, now, sign)


def verify_release(pin, release, detached, now):
    """Check an independently measured release and return its exclusive expiry."""
    return _verify(pin, RELEASE, _release(release), detached, now)


def issue_grant(pin, sign, raw, release, release_pin, release_signature, now):
    from .core_retry_v2 import parse_scope
    until = verify_release(release_pin, release, release_signature, now)
    scope = parse_scope(raw, release, now)
    need(scope.expires_unix <= until, "grant outlives release")
    return _issue(pin, GRANT, raw, scope.expires_unix, now, sign)


def verify_scope(source, raw, grant, release, now):
    from .core_retry_v2 import parse_scope
    need(type(raw) is bytes and 0 < len(raw) <= 16384 and digest(grant)
         and _sha(raw) == grant, "grant digest differs")
    rs = source.read_signature(RELEASE, None)
    gs = source.read_signature(GRANT, None)
    until = verify_release(source.read_pin(RELEASE), release, rs, now)
    scope = parse_scope(raw, release, now)
    need(scope.expires_unix <= until, "grant outlives release")
    _verify(source.read_pin(GRANT), GRANT, raw, gs, now, scope.expires_unix)
    return scope, (_sha(rs), _sha(gs))


def _jobs(view):
    from .core_retry_v2 import FIXED, GRAPH
    completed = {name for name, _, receipt in view.roster if receipt is not None}
    for name, job_id, _ in view.roster:
        # Early waiting placeholders are continuity constraints only.
        if not completed.issuperset(GRAPH[name]):
            continue
        yield name, canonical(dict(kind="ordinary-core-job-v2", grant_sha256=view.grant,
                                   release_sha256=view.release, repository_id=FIXED["repository_id"],
                                   run_id=FIXED["run_id"], attempt=FIXED["attempt"],
                                   head=FIXED["head"], name="validation / " + name,
                                   label=f"runspindle-strix-direct-{FIXED['run_id']}-{FIXED['attempt']}-{name}",
                                   job_id=job_id))


def verify_jobs(source, view, now):
    pin = source.read_pin(JOB)
    receipts = []
    for name, raw in _jobs(view):
        detached = source.read_signature(JOB, name)
        _verify(pin, JOB, raw, detached, now, view.expires)
        receipts.append((name, _sha(detached)))
    need(view.name in dict(receipts), "chosen phase not released")
    return tuple(receipts)


def issue_jobs(registration, state, details, pin, sign):
    """Separate issuer-side operation. No caller-provided names, IDs or snapshots."""
    from .core_retry_v2 import ATTEMPT, Registration, plan_claim
    need(type(registration) is Registration, "missing issuer readback")
    with registration.guard(state):
        registration._check(state, details)
        left, right = registration.worker, registration.reservation
        first = left._read(state, registration.grant, registration.release)
        second = right._read(state, registration.grant, registration.release)
        second.require_same(first)
        plan_claim(state, second)  # Read only. Reject remaps before calling the signer.
        need(type(pin) is Pin and left.read_pin(JOB) == right.read_pin(JOB) == pin,
             "job signer disagreement")
        now = right.now()
        need(positive(now) and second.observed <= now < second.expires
             and now - first.observed <= 30, "issuer readback expired")
        # Existing envelopes must agree even before the first fleet reservation.
        # An unavailable reader raises. Only verified absence permits initial issuance.
        pending = {}
        for name, raw in _jobs(second):
            old = left.read_signature(JOB, name)
            other = right.read_signature(JOB, name)
            checksum = state.get(f"{ATTEMPT}:signature:{name}")
            if old is ABSENT and other is ABSENT:
                need(checksum is None, "signed binding disappeared")
                pending[name] = raw
            else:
                need(type(old) is bytes and old == other, "job envelope disagreement")
                _verify(pin, JOB, raw, old, now, second.expires)
                need(checksum is None or checksum == _sha(old), "signed binding replaced")
        result = {name: _issue(pin, JOB, raw, second.expires, now, sign)
                  for name, raw in pending.items()}
        end = right.now()
        need(positive(end) and now <= end < second.expires and end - first.observed <= 30,
             "issuer observation expired")
        return result
