# Ordinary Core serial review for strix-ordinary-unblock-20261212T0452Z

**Stopped at the protected gate.** Platform `cf34b93df9740d49c31d2d1fc8d92002e59ceb01`
documents a [review preflight](README.md) and [V1 registration](../../tools/core_custody_epoch4/ORDINARY_CORE_RETRY_V1.md).
Neither provides a protected ordinary V2 operator, grant issuer or independently
pinned verifier. The E4 single-job handoff cannot authorize this cohort.

## Review artifacts

[Inventory](release-v2.json) · [In-memory builder](../../tools/serial_review/release_v2.py) ·
[Admission](../../tools/core_custody_epoch4/core_retry_v2.py) · [Tests](../../tests/test_core_retry_v2.py)

The builder checks the two base source hashes and exact replacement sites.
It adds explicit keyword-only opt-ins to the checkout worker reservation helper
and State.reserve in memory. The checkout worker, State, launcher and V1 files
remain unchanged. No registration is supplied by default. The sorted, zero-time
0444 USTAR source overlay has SHA-256
`0b6b7375304b8756a89b0cffc75784952001af9e3e947d79034635a0f2733b02`.
The separate inventory SHA-256 is
`60f0ee841c22a1e8be51abad116cdbc7b9b66beb76c550e8279ebbef527c1be6`.
Only source and inventory are retained. This overlay has no installation path.

## Required protected interfaces

1. A release custodian must independently measure the actual service and
   support import origins, immutable bytes, launcher, rollback set, policy,
   selector, receipt and original sealed a5 image. The deployed worker loads
   support State from `ca221100fa41117f9d8e1b98b05acef885b0e7ff`.
   That source, its maintenance backend and the separate verifier checkout
   are absent here. A qualified support integration must retain its existing
   image reference, custody around manager.lock and transaction, and clean
   source checks. Never nest this fixture's guard inside those locks.
   Any changed package requires its own release digest.
2. A protected **ordinary serial V2 grant issuer and independent signature
   verifier** must supply immutable canonical JSON bytes, their independently
   provisioned SHA-256 and the pinned release digest. The document consists
   of the inventory's grant_header fields at top level plus release_sha256
   and scope. Scope contains exactly fixed_scope plus original_receipt,
   candidate_policy, active_selector (SHA-256 each) and expires_unix.
   The graph authorizes names only. No successor IDs are accepted in scope.
   The actor constraint uses Platform's OWNER 329000935 for both actor fields.
   It is a required readback, not an observation of a rerun.
3. A protected operator must supply independent worker and State Source
   implementations. They authenticate the document, measure the release
   on kali-strix1, perform repository-scoped GETs, check custody and
   sealed archives, verify runner absence, evaluate local eligibility and
   provide trusted time. A verified absence reader must distinguish absence
   from inaccessible or ambiguous responses. Registration.preflight checks
   canceled attempt 1 and the complete historical cohort before returning
   a non-authorizing receipt. Dispatch requires separate authority.

No such providers, grant, approved expiry or live attempt were available or
sought. A callable identity check cannot establish provider independence.
The wrapper must pin implementations and their trust roots outside job data.

## Admission and rollback

Both reads bracket complete bounded attempt-2 rosters with current and
attempt-specific run checks. Only known job-local blocks permit a bounded
rescan. Uncertain eligibility stops. The eleven roots must be visible.
Five auth successes with verified teardown release mutation_2. Seven
partition successes with verified teardown release strix-linux-x64.
Any previously claimed job still lacking confirmed success and disposal
blocks the next claim. Each read has a 30-second bound and State checks
expiry again before allocation.

For this checkout the lock order is shared image custody, manager.lock,
then SQLite BEGIN IMMEDIATE for reservation. Worker preview releases its
guards before State independently acquires them. State binds every observed
name and reverse ID, including delayed arrivals, before inserting the chosen
claim, capacity row and event in one transaction. It rejects remapping,
disappearance, replacement grants and reuse across restarts. On uncertainty
stop admission, preserve ledger, original cleanup, serial and runner evidence,
and reconcile separately. A later physical recovery cannot turn failed
cleanup into success. Rollback retains committed claims and the same database.
Final aggregate teardown and CI acceptance still require protected observation.

## Offline reproduction

Run from the isolated checkout. Temporary SQLite fixtures stay under it.

```sh
export TMPDIR="$PWD" PYTHONPATH=.:tests:tools/serial_review
for mode in '' '-O'; do
  python3 -B $mode -m unittest test_core_retry_v2 test_core_retry_evidence \
    test_core_retry_gate_v1 test_core_retry_observer_v1 test_core_retry_registration_v1 \
    test_fleet_state test_strix_ordinary_companion test_strix_ordinary_core_auth_image \
    test_review_preflight || exit 1
  python3 -B $mode -m tools.serial_review.release_v2 | cmp - docs/core-serial-review/release-v2.json || exit 1
done
python3 -B tools/check_scaffold.py
```

CPython 3.14.8 passed 85 tests per mode including 16 V2 cases. Both manifest
comparisons and scaffold passed. Existing fleet State tests emit unclosed
SQLite ResourceWarnings. Fixtures load the generated worker and State from
archive bytes, use real local SQLite and manager locks and simulate shared
custody, GitHub, Core blob responses, verification, image identity and
physical teardown. V1 separately exercises blob hashing with synthetic
bytes. No protected host, image or live service validation occurred.
