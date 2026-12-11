# Review-only ordinary Core retry gate, v1

Neither this gate nor its tests create authority or register an executable
route. The canceled attempt and its E4 exact-single-job authority remain
unchanged. No production imports, policy or workflow changes are included.

A future versioned release must supply separate authenticated reads in the
worker and reservation paths. Both must authenticate the protected grant,
validate the exact workflow and fresh attempt with complete GitHub pagination,
and independently read current image/receipt/policy and teardown evidence.
Missing, expired, inconsistent or unverified input stops before launch.
Source callables are part of the trusted release; callers must never accept
these dataclasses from deserialized worker or GitHub payloads.

Integrate the reservation callback inside the existing State transaction
and shared image-custody lock, before inserting a resource. Its control
rows must commit or roll back with the capacity row; never call with an
independent transaction, restore an older database or recycle a committed
grant to clear an ambiguous result. Leave the old path and its receipts
unchanged, disable only the new route under approved controls after failure,
and preserve the ledger for diagnosis. Separate native retries use fresh
authority and freshly observed job IDs.

Offline: `PYTHONPATH=.:tests python3 -B -m unittest test_core_retry_evidence test_core_retry_gate_v1`
and repeat under `python3 -B -O`. These tests exercise the existing State
transaction against local fixture state, not production provider, signatures,
launch, GitHub dispatch or full CI.

## Read-only observer and inactive hooks

`core_retry_observer_v1.py` provides the new exact-attempt observer. It uses
the same repository-scoped GET contract as the E4 read-only observer. It
checks the requested attempt against the current run and checks both again
after reading the complete bounded jobs roster and independent custody and
teardown. Workflow and partition blobs are pinned to the head and rehashed
from Git object bytes. An unexpected page, job, actor, digest or changed run
fails closed. The declared small roster fits in one page; the empty second
page and matching totals are checked rather than trusting a count alone.

`core_retry_hooks_v1.py` provides distinct methods for the future worker
preview and reservation transaction. It has no registration, dispatcher,
state writer outside an existing transaction, or default provider. A future
approved binary must authenticate fresh signed scope through an independently
pinned verifier and detached digest, provide separate readback providers,
and place the hooks inside audited worker and State entry points. E4's
existing private sealed handoff is version 1 of its own fixed single-job
contract and cannot be reinterpreted as a fresh 13-job grant. Its protected
layout/issuer has not been changed here. This branch proves no available
signer, actual fresh attempt, live custody, or production readback.

Regression target: add `test_core_retry_observer_v1` to the offline command.

## Closed registration and owner review packet

The repository worker now has an explicit opt-in registration keyword. With
no registration the historical invocation returns through the same path and
does not import the retry hooks. The alternate path cannot accept a V1
custody proof, reuse an existing E4 gate, or alter the approved capacity.
It maps only the canonical and historic short Core repository names for
readback, preserves the established short ledger identity, and checks the
dispatcher's workflow/run/head/branch/image against signed scope. The
State hook rechecks custody under the shared lock and existing SQLite
transaction, commits its marker with the resource/event, and fails without
falling back to the old path.

The native adapter verifies the existing destroyed-resource, assigned
runner, pilot report, preserved sealed serial/archive and runner-removal
record forms. The platform wrapper still has to supply separately
source-pinned ledger/archive/registration-removal and image custody readers.
It must return the four exact verified pins, not the boolean result of a
legacy image check. Offline fixtures use real repository SQLite State and
the worker entry function; their custody backend, GitHub, sealed archive,
image path checks and verifier are isolated fixtures. Nothing installs,
opens, or modifies a protected state directory or creates a grant.

Review option: qualify a distinct versioned retry package while preserving
the live wrapper and both prior image receipts and ledgers. Before approval
require an independently built/hash-pinned package against the actual
deployed source layout, documented signer and immutable scope transport,
source-pinned witness callbacks at both reads, full closure hashes, exact
action/attempt and approved memory/capacity floors, old-route regression and
known-good route receipt. The installed E4 State already takes the custody
lock and checks one exact historical gate type. Its new version must place
the callback inside that existing lock and transaction, not acquire a
second lock recursively, replace its old gate, or copy the reviewed checkout
over it. Prove the signed scope and current exact image/receipt/selector
readbacks in protected preflight, then seek bounded qualification approval.
No current/future attempt was authorized by this branch.

Rollback: before acceptance, any unavailable, unauthenticated or drifted
input means the new route stays closed and nothing dispatches. If activated
later, stop new admission for only the new namespace and preserve both its
ledger and evidence. Do not roll back by clearing claims or swapping out the
live SQLite database. Retain and independently verify teardown of any
already accepted resource before restoring the unchanged legacy selector,
receipt, service and image pointers. The approved exact-head full retry
and marking CI recovered are separate from package qualification.
