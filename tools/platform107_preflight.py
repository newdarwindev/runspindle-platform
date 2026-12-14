"""Platform #107 review only. No writer, credential, file or network inputs."""
import hashlib
import re
import sys
from typing import NamedTuple

IMAGE = "233435fbd09b1ea3eb47a7caa373a623af984e7b12fa76504f5db6de5ccbfd67"
DEST = f"ordinary-generation-v1/sha256-{IMAGE}"


def scope():
    return {
        "purpose": "platform107-offline-review-v1",
        "repository": "newdarwindev/runspindle-platform",
        "head": "157c095cce694da106db2fa9efe6487dc7a05766",
        "workflow_id": 417676339,
        "destination": DEST,
        "sha256": IMAGE,
        "source_sha": "910aa7fd7bc1c62ce4334df46a1aae75481210c2",
        "controller_sha256": "71e64859b0e38992327194f5da43aabe573eee7cedcdde917a0a62d3ff7bbd79",
        "recipe_sha256": "210d9a8f11b25e86bd15ccb4bf459e145bbe808011b68c84bda99b264dc6aae9",
        "tool_closure_sha256": "7c7d4ed4bf8a888fedb2e4e24954a760bef8343a9485c16b10927868bec0b4ee",
        "inputs": {
            "quality": {"closure_sha256": "3b919750776dc130a3ae18d1026583c206a7166bc7c3877674e4ff3b69016a89"},
            "rust_closure": {"sha256": "c7dab05d815875689c703035b132785d397916c00189854aadb11e7c68a51eb5"},
            "runtime_builder": {"sha256": "d414b63cb391137ff973246ff251dc81ca0f34c6b5d47a5834a445b389092f3a"},
        },
        "guest": {
            "rust_closure_sha256": "c7dab05d815875689c703035b132785d397916c00189854aadb11e7c68a51eb5",
            "runtime_builder": {"archive_sha256": "9e872bae015df2787ef50be0a1fcd5d96b0f3f2a2f5b11414ef388f1dd61527c"},
        },
    }


class _Verified(NamedTuple):
    approval: dict
    statement: dict
    observed: dict
    legacy_bytes: bytes
    current: bool
    donor_bound: bool
    unused: bool
    immutable: bool
    destination: str
    status: str


def _authenticated_snapshot():
    """Reserved for an independently enrolled verifier, never caller input.

    Require separately authenticated scoped approval and signed provenance.
    Bind the private donor identity to both and independently read the original
    manifest bytes and build inputs. Reject ambiguous or conflicting fields.
    Require fresh custody, use and destination observations for that donor.
    """
    return None


def _exact(x, y):
    if type(x) is not type(y):
        return False
    if type(y) is dict:
        return x.keys() == y.keys() and all(_exact(x[k], v) for k, v in y.items())
    return x == y


def main(argv):
    if argv:
        return 2
    try:
        v = _authenticated_snapshot()
    except (OSError, ValueError, RuntimeError):
        return 2
    if type(v) is not _Verified or type(v.approval) is not dict:
        return 2
    if v.current is not True or v.donor_bound is not True:
        return 2
    expected = v.approval.get("legacy_sha256")
    if type(expected) is not str or not re.fullmatch("[0-9a-f]{64}", expected):
        return 3
    required = scope() | {"legacy_sha256": expected}
    if not all(_exact(x, required) for x in (v.approval, v.statement, v.observed)):
        return 3
    if type(v.legacy_bytes) is not bytes or not v.legacy_bytes:
        return 3
    if hashlib.sha256(v.legacy_bytes).hexdigest() != expected:
        return 3
    if v.immutable is not True or v.unused is not True:
        return 4
    if not _exact(v.destination, DEST) or not _exact(v.status, "absent"):
        return 5
    return 0


if __name__ == "__main__":
    rc = main(sys.argv[1:])
    print("HOLD" if rc else "Offline review only. No staging authority.")
    raise SystemExit(rc)
