# Durable existing-a5 qualification

DOT-STRIX-20261212T0904Z-DURABLE-A5 · Source-only, inactive, synthetic

**First protected action** is an independently authorized, stopped, read-only
custody survey. It requires a custodian who can fence all writers, attest
the installed release and rollback, and inspect the original lock, policy,
receipt, ledger and physical media. The package has no such credentials,
installer, pin enrollment or production reader. Do not stage a selector
on the strength of this packet.

## Offline build and verification

Run from the isolated checkout with the [pinned offline inputs](layout-v2.md)
available. The builder uses the installed isolated Python and PyCA 49.0.0.
It reconstructs the original and candidate sources in two disposable
directories and checks the deterministic bytes against the [inventory](durable-a5.json).
Retained output is create-only and verified on reuse.

```sh
python3 -IB tools/serial_review/durable_v2.py --retain
python3 -IB -O tools/serial_review/durable_v2.py --retain
cmp docs/core-serial-review/durable-a5.json .verification/durable-a5/handoff.json
sha256sum .verification/durable-a5/*
git --no-replace-objects -C /tmp/strix-integrated-review.N9MjT9aV/support bundle verify "$PWD/.verification/durable-a5/support.bundle"
python3 -B tools/check_scaffold.py
```

[Builder](../../tools/serial_review/durable_v2.py) ·
[Selector](../../tools/serial_review/durable_a5.py.inc) ·
[Entry tests](../../tools/serial_review/durable_fixture.py) ·
[Restart child](../../tools/serial_review/durable_restart.py)

The review ref was 1fe1d9082d49606194a459326088fdce97962b3d. Its local
successor f83ad9a0d4e27350a54d0b2b3b2a8166c62b315d supplied the
[existing receipt transition](existing-a5.md). The offline Git bundle
requires ca221100fa41117f9d8e1b98b05acef885b0e7ff and includes the reviewed
96834a61 and 1d7b26bf ancestors. The new child changes ordinary_generation
and State. The b155cfb035236cdc308e268c52ed97c0f4b0e304 service overlay
updates the dispatcher pin, launcher and installed generation copy. The
support diff is cumulative from ca221100. Git author metadata is synthetic.

| Review object | Git identity or SHA-256 |
|---|---|
| Support child | `8aa0164d3a5475472e526e6412a71d2d79d7957f` |
| Support tree | `12d61a4b48377e5b1e6e247e561d11b58384c712` |
| Dispatcher | `70394040961c5ed8865806174b157b5035c722ce61883a355f4d66811e0aa6dd` |
| Writer participants | `fe54f8d677f7e5666925b64ac1aa3620bf1b88d31e78729f4204dcb67437f579` |
| handoff.tar | `a617ce19f7466eef8958b964c7977ddce85203d509a5b3ee953f5adf83673b13` |
| Internal manifest | `a0bfb71f9b1e511dcfa0589fe4f1ee6953729b039861c13797ca67d2fe5a2283` |
| handoff.json | `569b73b9d4f7d9fbbeaccb05a64bcc03a61ee7943b460e855451551c436956db` |
| support.bundle | `c9b4850cc8d8f1eda169a18922fa3fae7b95e1c39085519cd254db37ccf98a2b` |
| support.diff | `7622c74ed6e96d1c7b46596f4708b8b659fc6b11f28497450eab605aac54ba20` |
| rollback.tar | `07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df` |

## Protected installation checklist

1. Freeze admission. Verify the real service working directory, support
   HEAD and clean status, independently pinned code and import origins,
   immutable metadata, routes, interpreter, dependencies and all installed
   writers including archive adapter and service entry points. Reconcile
   runners, guests, effects and references. Require a stopped ledger,
   preserved history, matching legacy cohort and released current references.
   No live control is provided here.
2. Under native custody verify the unchanged eight a5 pins, full physical
   image hash, exact canonical manifest, original qualification, file stamps
   and lock identity. Measure both complete canonical policies including LF.
   The writer subset in the table omits the lock and cannot serve as either
   policy hash. Production values remain unknown. Retain every original
   byte and the same SQLite database, WAL, manager and lock.
3. Independently verify every detached inventory leaf of the candidate
   and rollback in isolated immutable views. Require canonical path and
   import fidelity. The fixed policy path needs a protected installation
   mechanism that can present the candidate view under the original lock
   while preserving the predecessor. Verify both configurations before
   selection. Any change to a path, writer or dependency requires renewed
   qualification.
4. Require two distinct trusted 0750 root and fleet-group directories
   `ordinary-a5-selector` and `ordinary-a5-witness` immediately under
   maintenance.trusted_root. Require independent retention of the witness
   across snapshot restores. Verify local flock, exclusive creation, file
   and directory fsync, immutable seals, ACLs and crash behavior on the
   intended storage. Simultaneous privileged rewind of both histories
   cannot be detected by these files alone. Reject a deployment where
   both can roll back together without an independent freshness check.
5. Pin the SHA-256 of native canonical JSON for the ordered ledger entries
   `[absolute_path, device, inode]` of manager.lock and fleet.sqlite.
   The domain hash covers `root`, the ordered native `directories` identities
   and this `ledger` digest. The signed record extends the previous format
   with `kind=strix-durable-a5-v1` and `domain`. It binds epoch 1, image,
   original receipt, both policies, support, candidate and rollback. Verify
   independent package and transition Ed25519 pins, revocation and trusted
   time, separate activate and retire envelopes, and the [V2 grant and job
   protocol](ordinary-v2.md). Prior signatures are ineligible.
6. An authorized custodian must separately provision and seal the exact
   original anchors, one in each otherwise empty directory. Each immutable
   0440 root and fleet-group leaf is named for its phase and contains
   canonical JSON with LF, kind `ordinary-a5-checkpoint-v1`, domain hash,
   zero-based sequence, phase and signed record hash. No implicit genesis,
   auto-repair, directory discovery or initialization is implemented.
7. Supply an independently reviewed in-process `protected_factory` to
   launcher.main together with the separate V2 registration provider.
   It constructs the exact support `Protected` object. Its callbacks supply
   approved archive/support/writers/record pins, domain and ledger pins,
   separate signer identities and signatures, trusted clock, independent
   measurements of archive/support/writers/image/rollback/prior policy/new
   policy and positive quiescence. Missing configuration refuses launch.
   Check both installed and support reader hashes. The launcher verifies
   Git and binds the actual support reader for the lifetime of the call.
   The CLI supplies no authority.
8. The independently authorized stopped operator uses the same scoped
   `protected(readers)` interface and freshly opened native State.
   Reconcile first. With writers fenced, `advance(state, "stage")` must
   yield staged on fresh reconciliation. Verify matching installed bytes
   and policy before a separately controlled `advance(state, "activate")`.
   Selection is last. Require fresh active readback and both admission
   gates before considering any attempt. No production operation was run.

## Recovery and exact rollback

All mutations take exclusive custody, manager, then a State transaction.
The transaction checks the ledger without writing claims. The two outer
locks remain held through comparison, exclusive append, sealing, fsync
and readback. Authorization and measurements are checked again before
the witness append. The worker uses shared custody. State checks the
generation inside reservation and rechecks selection and ledger identity
after pending claims. Failed checks roll back the transaction.

| Fresh observation | Decision |
|---|---|
| Matching complete original or staged histories | Stay inactive |
| Matching active histories | Require fresh signatures, measurements, original receipt, references and V2 admission |
| Matching retired histories | Deny successor admission permanently |
| Torn pair, alias, partial or extra leaf, bad identity, uncertain cleanup or unavailable authority | Stay fenced, preserve evidence, escalate for independent reconciliation |

After any uncertain return, reopen State and call `reconcile(state)`
under the protected binding. Never replay an operation on speculation.
Retirement requires stopped, released resources and a distinct valid
retire envelope. Call `advance(state, "retire")` only from active.
Confirm retired in a fresh process, fence the successor, restore the
verified rollback service, launcher, support, installed reader and original
policy together and verify original admission against the same ledger.
Keep both histories, including retirement. Never reset claims or restore
a ledger snapshot. A torn pair has no automatic recovery path.

## Evidence and limits

Per mode the packet exercised 47 durable entry cases, nine rollback
checks, one separate unconfigured-launcher refusal and 12 restart
scenarios. The latter used 36 fresh interpreters, including nine deliberate
exits with status 86. Each phase tested normal return, exit before append,
exit between durable appends and exit after both before acknowledgement.
The middle case refused reconciliation and retry. Each retirement scenario
ran all 13 signed reservations and checked the same SQLite dump and 13
claims after reopening. Only public synthetic verification data passed
between processes via pipes. No private key was serialized.

The prior 104 baseline, 58 layout, 29 handoff and 45 existing-a5 executions
also passed per mode. Counts include repeated controls. Scaffold and
baseline inventory comparison passed. Existing SQLite ResourceWarnings
remain in the fleet tests.

The pinned stager again rejected the occupied a5 namespace and overlap
with ledger history. The [other selector publisher](../CORE_SUCCESSOR_SELECTOR_PUBLISHER.md)
requires an E3 spent marker, escrow and one quality job. Its source checks
that exact job and only two changed writers. It cannot qualify this reader
or the 13-job lifecycle. The ca221100 bounded selection tool observes jobs.

These tests cover process interruption on disposable disk. They simulate
ownership, filesystem immutable flags, a5 media, authority sources, host
observations, GETs, teardown and worker process boundaries. No power-loss
test, live provisioning, protected switch or CI acceptance occurred.
Acceptance still requires a fresh exact-head ordinary Core attempt with
all 13 jobs picked up and passing, independent runner and guest cleanup,
then sequential qualification of remaining lanes.
