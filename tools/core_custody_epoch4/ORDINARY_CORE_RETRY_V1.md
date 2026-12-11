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
