# Core ordinary serial recovery: integrated source review

Request `strix-core-closure-20261211T2058Z`. This is an inert source candidate and
a reconstruction of the old source for comparison. Neither archive is a
release for installation. This revision combines the pinned serial closure with
the separately reviewed host, audience, and freshness checks in the retry observer.
The review does not grant execution, retry, image
publication or cleanup authority. No CI, installation, protected readback,
host inspection, signer operation, service change or guest execution occurred.

## Reproduction

Use the read-only service, support, normalization and Core checkouts identified
in [the candidate manifest](candidate.json). Run from this branch with those
paths in the five shell variables below (the fifth checkout is the verifier pin). Both outputs must be new directories.
Only the recipe, tests, inventories and review notes belong in Git.

```sh
scratch=$(mktemp -d)
python3 -IBS tools/serial_review/verify.py "$service" "$support" "$normalization" "$core" "$verifier" "$scratch/normal"
python3 -IBS -O tools/serial_review/verify.py "$service" "$support" "$normalization" "$core" "$verifier" "$scratch/optimized"
for role in candidate rollback; do
  cmp "$scratch/normal/$role.tar" "$scratch/optimized/$role.tar"
  cmp "docs/core-serial-review/$role.json" "$scratch/normal/$role/manifest.json"
done
python3 tools/check_scaffold.py
```

The builder compares selected files with Git objects, verifies both Core blobs,
reproduces the 14-leaf sealed review overlay from 3dd78ad and extracts just
its versioned reservation seam and six retry modules. The overlay's internal
3188771 reference is historical. Its SHA-256 remains
`e67e3c126f7a6cac8dc6ff8dcf254ba7eeb3cff273dfb3b5cd45e9f7a64f8a95`.
It uses the f885069 worker with that single function replaced, updates the
source launcher's pilot hash and adapts the inactive hook to the support
transaction. The service State stays byte-identical. Only the candidate then
replaces the observer and its tests with the exact reviewed `7251f52a` Git
objects after checking the base observer digest. The original rollback archive
remains byte-for-byte unchanged. No issuer, signer,
executor, workflow or protected policy changes are included.

Each sorted USTAR uses mode 0444, zero UID/GID and zero mtime. The detached
archive pins in build.py cover names, contents, modes, manifests and padding.
The verifier compares two builds and reads back fresh trees, rejecting
missing, extra, linked, changed or mismoded files. The inventories include
the support source fingerprint participants. The installed/ entries are
copies of two matching support source files, never read from an installation.
These are source integrity checks in private temporary directories. They
do not establish host immutability, root ownership or safety against concurrent
replacement of checked paths.

| Artifact | Source leaves | Bytes including manifest | SHA-256 |
|---|---:|---:|---|
| candidate.tar | 48 | 716800 | `06feb6a6ea53d1ef4f2aafdf4e8018fe363f4d9cabae465619954e3368a6d139` |
| rollback.tar | 42 | 686080 | `07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df` |
| candidate.json | | | `4ef758a4b29765178f91994b82f224c53ecb3e422ab04c5524f69b35072d5546` |
| [rollback.json](rollback.json) | | | `8e6a757fe0ad855e07d4cd33e9e346bcc20bbfaa85d147cab94dcf3cb9a57efe` |

## What the serial path loads

The checked-in ordinary launcher extends the service tools.runner_fleet
package with the measured maintenance directory. Its serial companion
passes batch=None to one direct worker. In run(), disabled expansion flags
select support ca221100 and prepend its tools directory. The resulting
runner_fleet.state.State is also single_probe.State. The support host
helper resolves tools.runner_fleet.memory from service and
tools.runner_fleet.image_maintenance from the measured extension. Support
State uses its own relative runner_fleet.image_maintenance import.
These two maintenance modules have identical source and distinct Python
identities. The worker's receipt and direct Backend come from service
tools.runner_fleet.backend. Support single_probe imports runner_fleet.backend.
Backend construction is downstream of the test stop.

The original overlay's tools.runner_fleet.state.State would miss this
reservation. Support State.lock takes shared image custody before manager.lock
when configured. Its transaction takes custody around SQLite BEGIN IMMEDIATE,
schema checks and commit or rollback. The candidate keeps that transaction and
its durable image_reference_v1. An explicit retry registration rechecks inside
it before allocation. Tests observe four control inserts, one resource and
one event in one commit and inject event failure to verify rollback. Ordinary
calls omit retry registration. No registration source or live authority is
provided. A synthetic retry uses a different scope, fresh IDs and fake custody.

## Historical replay and scope

[Public Actions run 48514187992](https://github.com/newdarwindev/runspindle-core/actions/runs/48514187992)
was returned by the push lookup for head
`8fd353625fb7724ae0aadd4b6ff16a36b4b3c898` as cancelled validation #160,
workflow 417698608. The jobs listing returned 13 terminal names, IDs and
conclusions recorded in replay.py. Component and mutation_4 succeeded,
mutation_2 was skipped, the aggregate failed and nine jobs were cancelled.
The connector returns the latest attempt and omits labels and attempt number.
Direct attempt-specific retrieval was unavailable. Attempt 1, repository
1456479093 and branch `ci/core-a5-shared-lock-qualification-20261210` are
request inputs. Labels come from the pinned workflow. Actor and queue states
are fixtures. Neither completed Astra plan was available for comparison.

The public head's workflow blob `744358f5cf2653f7bb39d38323b9331271967e7d`
and partition blob `5adb7a992f9d10dbc836f5af6c15e6db4a40173c` were rehashed.
Their respective SHA-256 values are
`719362f331d15c65c325255c4aad5ba68cb40701d2ea6145a02c080554982ecc`
and `60b08204f849766f85b56b99d0d365c11ef7f3bbe8914609bfa800e243da1381`.
All eight pins come from the latter, including image
`a5db32338fd6721c53e5b5078d82220c4186181a25da28b6aee726787f632cd0`.

The eleven roots are quality, component, rust, mutation_1, mutation_3,
mutation_4 and auth_1 through auth_5. All five auth receipts precede
mutation_2. The seven partitions feed strix-linux-x64. The terminal run
is rejected. A later authenticated attempt-specific readback separately
confirmed all 13 historical job IDs and exact generated labels. It proved
no new attempt or authorization. Separate queue fixtures exercise each stage. For example,
job 149039841933 remains `validation / auth_2` with label
`runspindle-strix-direct-48514187992-1-auth_2`. Only the policy and manifest
checks use `validation / mutation_2`. Both exact-head policy reads still occur.
The old minimum-ID selection repeats that rejected job ahead of quality
149039842011. The fixture bounds rescans with the existing exclusion tuple,
selects ready quality, stops when all are blocked and resets on the next scan.
This models a known job-local block. No automatic live skip, retry on
uncertainty or cross-run fairness guarantee was added.

## Evidence and remaining gates

CPython 3.14.8 passed 85 test executions per mode, normal and -O, with
byte-identical archives. Each mode ran eight baseline cases, eight candidate
cases, 61 candidate regressions and the same eight cases after rollback.
The 61 comprise evidence 10, gate 9, observer 12, support registration 9
(including one added atomicity check), fleet State 5, companion 8 and
f885069 image tests 8. Scaffold structure passed separately. Negative
cases cover workflow, head, attempt, label, policy, eight manifest pins,
wrong image, wrong module, incomplete source, truncation, custody drift,
duplicate reservation and rollback. No live acceptance is inferred. The observer's freshness floor is a per-check
source constraint, not a signed lifetime for a full serial run. Before any
protected rollout, independently verify the trusted signer, pinned code and
policy/receipt pair, and allowed attempt lifetime. Do not wait for downstream
jobs to exist before verifying the first ready roots; bind and verify any
delayed jobs against the exact workflow as they are materialized.

The launcher runs with fixture ownership and paths. The harness intercepts
watch and drives the wired serial function synchronously, without a child
process. Host checks, support Git subprocess results, network, GitHub,
budget, sealed image verification and coordination are simulated. Actual
source identities are checked separately. Synthetic teardown records an
uncertain pilot_result first and a later direct_recovery in a separate
destroyed event. Both survive reopening SQLite. Physical checks are mocked.
No historical teardown chronology is asserted from GitHub conclusions.

## Read-only review of the retry phases

The separate `review_preflight.py` fixture cannot authorize a rerun or start a
runner. Before dispatch, it requires proof of the exact canceled predecessor,
a complete prior job ID inventory, and verified absence of the successor.
Only readbacks evaluated by independently trusted approval, artifact, and bundle
verifiers could be used in a future protected operator. No such operator or
signer is implemented here.

After materialization, a complete observed API snapshot is distinct from the
permitted full cohort. Require the workflow's 11 initially available jobs, and
verify each observed name, label, fresh ID, and attempt. Do not require
`mutation_2` or the aggregate before their dependencies run. The synthetic
phase fixture uses a small graph to test this distinction, not real approval
or GitHub job IDs. Both phases issue review receipts with `authority=False`.

```sh
python3 -B -m unittest discover -s tools/serial_review -p test_review_preflight.py
python3 -B -O -m unittest discover -s tools/serial_review -p test_review_preflight.py
```

All 10 phase fixture tests passed in each mode. The separately pinned worker and
rollback replay passed 85 test executions per mode. These are offline checks,
not as-run CI evidence, permission to dispatch or a replacement for cleanup
receipts. This commit changes no workflow, protected policy or live host.

## Rollback and independent readback checklist

1. Keep activation closed. Reconcile the two plans and obtain independently
   verified attempt-specific metadata. Require separate authorization and
   review of any future executable release. The original clean support HEAD
   check cannot validate a modified support State in place. A reviewed
   successor support identity, dispatcher pin and matching custody fingerprints
   would be required. Never bypass these checks.
2. Before any separately approved transition, record the complete prior
   immutable release identity, launcher, companion, checker, both backends,
   both State origins, maintenance participants, workflow and image bindings.
   Compare independently read bytes, canonical paths, ownership, modes and
   complete inventory. Stop on a mismatch or partial set.
3. On uncertainty keep admission stopped. Preserve the first failure,
   resource and claim ledger, image references, original archive and runner
   identity. Independently reconcile guest stop, payload disposal, sealed
   serial identity/digest and runner absence. Append later physical recovery
   separately. Never turn failed teardown into successful job evidence.
4. Under separate operational authorization restore only the full previously
   verified set as a unit. Never rewind SQLite, release uncertain capacity,
   reuse authority or mix versions. Independently read back every leaf and
   import origin in a fresh process. Verify prior behavior and unchanged
   ledger before a separate resume decision. The offline rehearsal extracts
   rollback.tar afresh and repeats the negative auth and positive quality
   controls. It does not switch a live selector or change host files.
