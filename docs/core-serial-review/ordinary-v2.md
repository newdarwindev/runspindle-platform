# Ordinary Core serial signing review

Request `strix-signer-verifier-implement-20261212T0657Z` extends
`c80ba7a7e6300cade10f304baa310da25071aa9c`. The grant retains the original
`strix-ordinary-unblock-20261212T0452Z` scope and Platform base. This change
adds source interfaces only. No production key, issuer or reader is configured.

**Stopped at the protected gate.** Platform `cf34b93df9740d49c31d2d1fc8d92002e59ceb01`
documents a [review preflight](README.md) and [V1 registration](../../tools/core_custody_epoch4/ORDINARY_CORE_RETRY_V1.md).
Neither provides a protected ordinary V2 operator, grant issuer or independently
pinned verifier. The E4 single-job handoff cannot authorize this cohort.

## Review artifacts

[Inventory](release-v2.json) · [In-memory builder](../../tools/serial_review/release_v2.py) ·
[Admission](../../tools/core_custody_epoch4/core_retry_v2.py) ·
[Signatures](../../tools/core_custody_epoch4/core_retry_signatures_v2.py) ·
[Entry fixture](../../tests/test_core_retry_v2.py) ·
[Signature tests](../../tests/test_core_retry_signatures_v2.py)

The builder checks the two base source hashes and exact replacement sites.
It adds explicit keyword-only opt-ins to the checkout worker reservation helper
and State.reserve in memory. The checkout worker, State, launcher and V1 files
remain unchanged. No registration is supplied by default. The sorted, zero-time
0444 USTAR source overlay has SHA-256
`0c0b25c0e2f2ffe146f48ec50c5fb78a355d82ca0999ca84cbe44efc9e3c0f86`.
The separate inventory SHA-256 is
`416234231cbe8242a4efffaed7d4c30f1759842f4d9ac839d143ca340ec74e8a`.
Only source and inventory are retained. This overlay has no installation path.

## Signature contract

The fixture uses Debian-installed PyCA cryptography 49.0.0 with OpenSSL
3.6.5. The module requires that cryptography version. An operator must
independently qualify the interpreter, distribution provenance, native
libraries and exact installed bytes. The version check alone cannot attest
those bytes. The release omits third-party packages and all keys.

Each signature covers the ASCII prefix `strix/ordinary/v2/`, its purpose,
a NUL byte, the canonical header, another NUL byte and the canonical payload.
The detached envelope is the header plus a lowercase hex Ed25519 signature.
The header binds version 2, algorithm Ed25519, purpose, signer ID, SHA-256
fingerprint of the raw public key, exclusive Unix expiry and payload SHA-256.
The verifier reconstructs the entire header from the enrolled pin, payload
and checked expiry. Canonical JSON uses sorted keys, ASCII escapes and compact
separators. Envelopes are bounded at 1,024 bytes and grants at 16,384.
Duplicate keys, unexpected fields and noncanonical encodings fail closed.

| Purpose | Source interface | Evidence |
|---|---|---|
| release | `issue_release`, `verify_release` | Independently measured package digest, original a5 digest, Platform base and host |
| attempt-grant | `issue_grant`, `verify_scope` | Verified release, exact grant bytes and externally pinned grant digest at verification. Lifetime cannot exceed release expiry |
| exact-job | `issue_jobs`, `verify_jobs` | Grant and release digests, repository, head, run, attempt, exact name, label and fresh ID. Expiry equals grant expiry |

The job issuer accepts neither numeric IDs nor caller snapshots. It holds
shared custody and the manager lock while two independent readers authenticate
the parents and observe the same stable roster and teardown. It validates
ledger continuity without writing. Only newly eligible identities receive
signatures. An early waiting row can constrain future ID continuity but
cannot authorize a dependent job. Existing signatures must verify and agree.
Issuer readers may return `ABSENT` only on verified absence. Missing data,
`None`, reader errors and lost committed signatures stop issuance.
The protected store must serialize publication by grant and name with
create-only semantics and a unique reverse ID index. Reconcile any ambiguous
publication before another issue operation. No store is supplied here.

## Required protected interfaces

1. A release custodian must independently measure the actual service and
   support import origins, immutable bytes, launcher, rollback set, policy,
   selector, receipt and original sealed a5 image. The recorded ordinary worker loads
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

## Independent operator handoff

Under separate authorization the trust administrator would enroll a signer
identity per purpose through an approved signing service. Verify each raw
32-byte Ed25519 public key and SHA-256 fingerprint through an independent
channel, confirm the signer controls that key, and install purpose, signer
ID, public bytes, fingerprint and current revocation state in immutable
operator-managed policy. Keep signing capabilities outside the worker and
State. Only an issuer receives a bounded sign callback. Pin each verifier
reader separately to approved policy and transport. Resolve by required
purpose, never by a key suggested by the envelope. Refresh revocation
information at every read and stop on uncertain or stale policy. A change of
trust requires independent review and reconciliation of outstanding claims.

Stage a complete successor in an inactive versioned location with selection
disabled. Verify immutable ownership, modes, inventory and independent
readback of each leaf, the original receipt and a5 bytes, image maintenance
fingerprints, memory and one-slot capacity, policy and selector pairing,
and a complete known-good rollback set. The ordinary worker prepends support
tools and imports `runner_fleet.state.State`, also used by
`runner_fleet.single_probe.State`. Mixed mode uses `tools.runner_fleet.state`.
The verified [rollback](rollback.json) and [candidate](candidate.json)
inventories contain different support State hashes. Neither matches this
checkout overlay. The pinned support object is unavailable here. The fixture
checks the worker import branch and inventory digests. Actual module origins,
support transaction, image_reference_v1 and maintenance lock ownership must
still be verified in a fresh qualified process using the recorded
[origin checks](../../tools/serial_review/replay.py).

Only after those checks could the release custodian sign the measured
successor. An independently authorized grant issuer would check the release
and exact scope, and an operator would verify the canceled predecessor and
absence of attempt 2 before any separate dispatch decision. After each phase
materializes, publish and independently read back the exact-job envelopes.
Qualification, activation and dispatch remain distinct protected decisions.

## Admission and rollback

Worker and State reads bracket complete bounded attempt-2 rosters with current and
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
claim, capacity row and event in one transaction. The transaction records
parent and job signature digests and repeats the observation before
allocation. Cancellation or revocation rolls back pending writes. It rejects remapping,
disappearance, replacement grants and reuse across restarts. On uncertainty
stop admission, preserve ledger, original cleanup, serial and runner evidence,
and reconcile separately. A later physical recovery cannot turn failed
cleanup into success. Rollback retains committed claims and the same database.
Final aggregate teardown and CI acceptance still require protected observation.

For an authorized rollback, freeze new admissions, reconcile all accepted
resources and preserve both failed and later recovery evidence. Restore
only the independently verified prior immutable package, selector, policy
and receipt set together. Verify imports and the same claim ledger before
any separate resume decision. Never rewind SQLite, recycle a grant or
enable a legacy route to evade a refusal. The source rehearsal rebuilt
the parent from its Git archive in a disposable checkout subdirectory and
matched the parent inventory SHA-256
`60f0ee841c22a1e8be51abad116cdbc7b9b66beb76c550e8279ebbef527c1be6`.
A separate fixture reopened committed claims with the original State.

## Offline reproduction

Run from the isolated checkout. Temporary SQLite fixtures stay under it.

```sh
export TMPDIR="$PWD" PYTHONPATH=.:tests:tools/serial_review
for mode in '' '-O'; do
  python3 -B $mode -m unittest test_core_retry_v2 test_core_retry_evidence \
    test_core_retry_gate_v1 test_core_retry_observer_v1 test_core_retry_registration_v1 \
    test_fleet_state test_strix_ordinary_companion test_strix_ordinary_core_auth_image \
    test_review_preflight test_core_retry_signatures_v2 || exit 1
  python3 -B $mode -m tools.serial_review.release_v2 | cmp - docs/core-serial-review/release-v2.json || exit 1
done
python3 -B tools/check_scaffold.py
```

The fast local subset runs directly with
`python3 -B tests/test_core_retry_signatures_v2.py` and again with `-O`.
It exercises the generated worker reservation helper and SQLite State.

| CPython 3.14.8 fixture run | Tests per mode | Normal | Optimized |
|---|---:|---:|---:|
| Clean parent | 85 | 0.693 s | 0.693 s |
| Signature subset | 19 | 0.966 s | 0.980 s |
| Complete candidate | 104 | 2.608 s | 2.633 s |
| Reconstructed parent | 85 | 0.708 s | 0.704 s |

All passed. These are single-run unittest timings. The subset covers signature
faults and cancellation while the full run also checks prior routes, custody,
image and recovery. No measured benefit justified deleting checks. Both
manifest comparisons and scaffold passed. Existing fleet State tests emit
unclosed SQLite ResourceWarnings. Fixtures use real ephemeral Ed25519 keys
without persisting them, real local SQLite and manager locks. They simulate
protected policy, shared custody, GitHub, Core blob responses, image identity
and physical teardown. V1 separately exercises blob hashing with synthetic
bytes. No protected host, image or live service validation occurred.
