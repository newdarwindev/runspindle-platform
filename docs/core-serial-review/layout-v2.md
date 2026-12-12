# Ordinary V2 replay against the deployed source layout

Request `strix-core-exact-support-integration-20261212T0715Z` builds from
`7c6609d5a700aeabbf84495c3efdadb2c983857a`. **Offline source evidence only.**
Neither archive carries activation authority, production pins, credentials,
a job grant, a provider or an image. The production checkout and fleet
database were outside the replay.

## Protected gate

The first prerequisite is an independently approved, immutable successor
support revision and matching dispatcher qualification for the existing
sealed a5 image. The clean support HEAD check still expects ca221100. The
generated support State and dispatcher have new hashes. A changed support
tree cannot satisfy that check in place. The generation certificate also
binds the hash of the entire writer policy. A fixture using the predecessor
State and dispatcher fingerprints in that certificate failed at
`require_root_image_maintenance_coordination` before any reservation.

The custodian must independently measure the successor import origins,
lock identity, every writer participant, service launcher, checker and
rollback set. Qualify the matching writer policy, generation receipt and
selector under the protected procedure for the unchanged image. Preserve
the original policy, receipt and ledger. If the existing write-once
generation cannot support a successor, keep admission closed pending a
reviewed transition. A changed support revision, dispatcher pin or bundle
requires a new build, detached digest and replay. Do not install this
archive over a checkout or treat the fixture's Git responses as proof.

The [signing handoff](ordinary-v2.md) still applies. Production release
verification, the three independently enrolled signing identities and public
pins, revocation readers, independent worker and reservation providers,
immutable signature storage, approved attempt lifetime, exact predecessor
readback and separate dispatch authority remain unconfigured. Activation,
physical teardown and CI acceptance require separate protected evidence.

## Reproduction and review

Run from this checkout with the supplied offline trees and original archives
at `/tmp/strix-integrated-review.N9MjT9aV`. The [builder](../../tools/serial_review/layout_v2.py)
reads pinned Git objects and checks prior tar digests before parsing. Each
invocation builds twice, compares all bytes to the detached inventory,
starts fresh interpreter processes and removes its disposable fixtures.
The optional retain flag keeps only read-only archives and the inventory
under `.verification/ordinary-layout-v2/`. Existing outputs must match exactly.

```sh
python3 -IB tools/serial_review/layout_v2.py --retain
python3 -IB -O tools/serial_review/layout_v2.py --retain
sha256sum .verification/ordinary-layout-v2/*
```

The [detached inventory](layout-v2.json) identifies each leaf, input revision
and archive. Both USTARs use sorted regular files with mode 0444 and zero
UID, GID and mtime. The JSON inside each tar covers its own source leaves.
The detached inventory also records the V2 archive and internal manifest hashes.

| Artifact | SHA-256 |
|---|---|
| ordinary-v2.tar, 50 leaves, 747520 bytes | `388b809911b45d28c4647887c1f1e3f073867a5096c8f01b7764d559bfb84519` |
| Internal V2 manifest | `98324d35638ab5ca6b94e97c840bfa008c306ae6d474a17600edfff482657f18` |
| Detached layout-v2.json | `7f4c58dfb4304b731618ae4aa6dedb78ce9ccd1403afd18c1b9ce5c834845487` |
| Original rollback.tar, 42 leaves | `07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df` |
| Prior candidate.tar | `06feb6a6ea53d1ef4f2aafdf4e8018fe363f4d9cabae465619954e3368a6d139` |

The rollback archive is byte-identical to the supplied input. All selected
service and support Python sources in it match b155cfb and ca221100 Git
objects. The builder reproduces the V1 State change on the original State
and checks the normalized f885069 worker delta and 7251f52 observer.
[Single-site replacements](../../tools/serial_review/support_seams_v2.py)
derive the new worker, launcher, registration and support State. The
Ed25519 module is copied verbatim from 7c6609d. Service State, both
backends, single_probe, image maintenance, generation admission and the V1
modules retain their reviewed bytes.

## What the replay establishes

The [fixture](../../tools/serial_review/layout_replay_v2.py) invokes
`launcher.main`, dispatcher `main`, the wired ordinary `run_parallel`,
`run_worker`, `run`, `reserve_direct_job` and support `State.reserve`.
The launcher accepts only an in-process optional provider and clears it on
exit. No CLI or environment selector enables V2. A configured provider
returning no registration fails closed. The unconfigured path exercises
both ordinary and explicit V1 registration behavior.

The serial worker already holds shared image custody and the manager flock.
The new support check binds ownership to that State instance, process,
thread and maintenance object. Worker preview uses the existing lock.
The issuer takes the support lock separately outside the worker.
Support transaction custody participation encloses BEGIN IMMEDIATE, real
`ordinary_generation.verify_admission`, durable `image_reference_v1`,
signature and claim inserts, the resource and the event. Cancellation
after pending claims and injected event failure both roll back.
Each successful worker acquisition takes the manager lock once. The
dispatcher and State independently check the generation. Service
`tools.runner_fleet.backend` remains distinct from support
`runner_fleet.backend`, and the worker's State is exactly
`runner_fleet.single_probe.State` from the generated support tree.

The 13-job case uses fresh fixture IDs, real Core workflow and partition
blobs served as mock GETs, in-memory Ed25519 keys, one slot and 7 GiB.
Both delayed jobs first fail without their own bindings. Synthetic
completion records must pass native cleanup and archive validation.
After all 13 fixture resources are released, a fresh interpreter imports
the original rollback State and checks all claims and the entire SQLite
dump digest. This tests ledger compatibility only. Keep admission frozen
during any authorized reversion, reconcile outstanding effects, restore
the verified prior set as a unit, and never rewind the database.

The watcher loop is intercepted. A synchronous child runs the real worker
and stops immediately after reservation. Fixture paths, ownership, immutable
file flags, sealed image digest verification, Git support responses, host
policy, network, capacity observations, runner inventory and physical
disposal are simulated. The tiny inert file exercises real inode, mode,
certificate, lock and reference checks. No VM, live job, host helper or
network request is needed. The fixture does not qualify service startup,
physical image contents, lock contention across processes or elapsed
production timing.

## Test results

CPython 3.14.8 passed the full [104-case baseline](ordinary-v2.md#offline-reproduction)
and both manifest comparisons. Scaffold passed separately. The baseline
still emits the known unclosed SQLite ResourceWarnings.

| Test executions | Normal | Optimized |
|---|---:|---:|
| Unchanged baseline | 104 | 104 |
| Prior candidate replay and V1 registration | 16 | 16 |
| V2 package with provider absent and V1 registration | 16 | 16 |
| Signed V2 worker controls | 17 | 17 |
| Original rollback replay and ledger reversion | 9 | 9 |
| Total | 162 | 162 |

The signed controls also reject an expired or too-short grant, lost
signature, partial release, absent manager ownership, wrong writer policy,
changed manifest pin, changed generation receipt inside State, replay
after restart, uncertain teardown and missing runner removal. Expected
rejections can print dispatcher errors during a passing run.
