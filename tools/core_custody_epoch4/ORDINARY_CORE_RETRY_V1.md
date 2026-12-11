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
