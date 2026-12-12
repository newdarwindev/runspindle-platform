# Existing a5 transition review

DOT-STRIX-20261212T0849Z-EXISTING-A5-TRANSITION · Offline synthetic integration only

The pinned ca221100 stager has no eligible republish path for this generation.
Its no-apply preview returns blocked (2). Calling its real `stage_image`
against the occupied disposable a5 path with the eight pinned fields rejects
the destination. After one released reference, `freeze_legacy` also rejects
the namespace overlap. Moving or deleting the original to make space would
invalidate the qualification. Keep the original write-once namespace.

## Reproduce from the isolated checkout

```sh
python3 -IB tools/serial_review/transition_v2.py --retain
python3 -IB -O tools/serial_review/transition_v2.py --retain
git --no-replace-objects -C /tmp/strix-integrated-review.N9MjT9aV/support bundle verify "$PWD/.verification/existing-a5/support.bundle"
sha256sum .verification/existing-a5/*
```

[Builder](../../tools/serial_review/transition_v2.py) ·
[Generation checks](../../tools/serial_review/existing_a5.py.inc) ·
[Fixture](../../tools/serial_review/transition_fixture.py) ·
[Detached inventory](existing-a5.json) · [Prior handoff](handoff-v2.md)

The builder replays the pinned b155cfb service and ca221100 support inputs,
reconstructs 96834a6170b13d089c9ad117a9c4879b61367fde, and adds a child
changing only ordinary_generation and State. The dispatcher pins the child.
The launcher pins the dispatcher and identical installed generation reader.
The 7c6609d5 signature implementation is unchanged. Both builds must agree
with each other and the checked-in inventory. The bundle contains both
commits above ca221100. The support diff is cumulative from ca221100.

| Object | Git identity or SHA-256 |
|---|---|
| Support child | `1d7b26bff8ede26d839f5fbb1d54381dcafa380d` |
| Support tree | `1209dc594a694cd7f90100373174b52de10e7b76` |
| Dispatcher | `51f074fa38df82a59617da1153433b303b815b94ddf1ccda49318a1f0978fc53` |
| Writer participant set | `d22f0f17a47141ea537407a4b301e8b610eec2671d0767c216d4d7470d3e2919` |
| handoff.tar | `c673b4f820625ad790f4ccab16e283c9b804268ef3db1d204014b7db302c464d` |
| handoff.json | `3580314a66b76065d9d313c55dc21867a9b1a7be1a33ef4d1397da657d5b03fd` |
| support.bundle | `f13346beb6bf22b6f0f6ab120bb20d8040a99dd00f01126cc74693d693496bca` |
| support.diff | `2aa22b72147084afbd2912449d07563e6da16c6811169ba1dfbb5dc7595b712e` |
| rollback.tar | `07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df` |

## Admission and retirement

The child is dedicated to the existing a5 generation. It accepts only the
original canonical receipt. The verifier reconstructs the original policy
from the held policy by restoring three fixed predecessor fingerprints
(State, dispatcher, generation reader). It requires the exact original
writer set including external coverage. Every other field comes from
native custody, including the same lock identity. It reconstructs the
certificate with the native directory, manifest and image identities and
checks the frozen cohort and current durable references. The protected
measurement must independently match **both** complete policy hashes.

The one-shot record binds kind `strix-existing-a5-v1`, epoch 1, a5 digest,
original receipt digest, predecessor and successor policy digests, rollback
archive digest, support commit and candidate archive digest. Hash native
canonical JSON including LF. The independent transition signer signs the
release envelope for the hash of canonical `{action, record}`, with action
`activate` or `retire` and record equal to the record hash. The package
requires a separate signed archive digest and a different public key.
Retirement requires its own current authorization even if the package has
expired. It confers no admission. No keys are retained.

* Stage and activate each verify the package, transition and protected
  measurements afresh. Only the active record permits admission. The worker
  and State independently invoke the generation verifier. State requires
  V2 registration for this path, compares the selected archive to the
  registration, then checks again after pending claims inside SQLite.
* Exclusive custody precedes manager.lock and the State transaction during
  phase changes. The transaction only reads. The protected compare-and-swap
  and readback run under both outer locks. The sequence is original → staged
  → active → retired. A failed or ambiguous operation requires reconciliation.
  Never infer absence, reset the epoch or automatically fall back.
* On rollback, drain and verify teardown, authorize retirement, fence the
  successor and restore only the exact prior launcher, service, support,
  installed readers and policy together. Revalidate the unchanged original
  qualification with ca221100 and the same ledger before reopening. Never
  roll back the ledger, claims, references or protected retirement history.

## Production prerequisites still open

1. An independently authorized custodian must qualify immutable source and
   rollback closures, actual Git and module origins, interpreter and crypto
   provenance, canonical routes, host policy, archive adapter and unit entry
   points. Independently measure the unchanged sealed a5 bytes, all eight
   pins, manifest, original receipt, historical boundary, lock inode and
   bytes, all writers and both native full policies. Any byte or path change
   requires renewed review. Production policy and receipt hashes remain null.
2. Provide a separately reviewed protected integration for `PROTECTED`.
   It must supply independent immutable approved pins and fresh measurements,
   trusted time, revocation-aware separate pins and signed envelopes,
   quiescence evidence and a durable monotonic selector with atomic
   compare-and-swap, crash recovery and readback. The fixture models the
   selector in memory only. Production must fence every writer, stop admission,
   reconcile guests, runners, retained references and uncertain effects,
   and keep the previous generation recoverable throughout.
3. In particular, native maintenance accepts only its fixed production
   policy path. A protected installer must qualify the inactive candidate
   in an isolated view of that canonical path under the same lock, then
   coordinate the complete configuration switch and publish selection last.
   This checkout provides no installer, alternate path option or persistent
   selector. Mixed configurations must stay stopped.
4. Require the [ordinary signed grant and exact-job readers](ordinary-v2.md),
   independent issuer and reservation evidence, fresh attempt eligibility,
   teardown and replay controls, one 7 GiB slot and all existing CI checks.
   Neither the fixture nor the historical attempt grants production authority.

## Test receipt

In each mode, 36 transition cases and 9 rollback checks passed. The prior
handoff (29), layout (58) and baseline (104) also passed, totaling 236
executions per mode including repeated controls. Scaffold and the baseline
release inventory comparison passed. Existing fleet tests emitted SQLite
ResourceWarnings.

The signed worker exercised 11 roots and two deferred jobs. Retirement
preserved every artifact stamp and digest checked by the fixture. The
original verifier accepted the same receipt and references, and a separate
rollback process reopened all 13 committed claims with an identical ledger
dump. A separate nonempty legacy fixture rejected a missing historical row.
Other controls include both mixed pairings, wrong measurements or lock,
forgery, expiry, revoked authorization inside State, staged interruption,
replay, partial publication, uncertain teardown and late retirement rolling
back pending claims.

Git checks, launcher verification, worker reservation, flock, native
generation checks, signatures and SQLite ran against disposable data.
Ownership, immutable flags, physical image hash, protected readers, remote
GETs, guest lifecycle, host observations and the process boundary remain
synthetic. No production cutover or crash durability has been demonstrated.
