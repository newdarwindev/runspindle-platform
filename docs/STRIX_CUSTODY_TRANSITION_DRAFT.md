# Draft: versioned Strix dispatcher custody transition

This is **source-only integration**, verified with disposable data. It adds an opt-in worker path with a paired reservation implementation in the custody-support draft; no bootstrap activates either. No installed helper, host policy, image, manifest, lock, or original immutable qualification receipt changes. This does not establish live qualification.

## Problem and trust model

The current v1 policy admits one exact dispatcher digest. The immutable original
receipt includes the v1 writer-policy digest, so changing the dispatcher alone
does not work. Further, changing the custody code changes the source
fingerprints in the existing policy. Never edit or replace the original receipt
or make the old dispatcher vouch for different bytes.

A protected transition must bind the independently approved active epoch and
exact transition record, old receipt and dispatcher, same lock identity, sealed
image and manifest, unchanged legacy reference boundary and exact candidate
dispatcher, verifier and reviewed writer-policy fingerprints. Where the new
writer policy differs, the root installer must independently reconcile the
writer set; a new digest is not proof of unchanged coverage.

## Required integration before installation

The current runtime has two admission gates. The worker in
tools/strix_pilot.py (require_root_image_maintenance_coordination) must verify
the exact worker and workflow, all eight pins, the full image bytes and
immutable metadata, the installed policy/writers, the trusted epoch selection
and transition under the real custody lock; only then run verify_worker_transition.
The production FleetState reservation path in tools/runner_fleet/state.py on
the custody-support base must independently read and verify the same evidence
inside its original locks/transaction and call verify_reservation_transition.
A worker proof is **not** a reservation capability. Changes between checks
are fatal. A reference preflight must exercise both gates without reserving a row.

Build the worker and custody-support integration in separately reviewable exact
revisions before rollout; every source covered by the existing policy must
match its reviewed generation. Keep both configurations available, preserve
the existing single-slot coordinator and resource invariants. Under the original
exclusive custody lock and no active/uncertain resources, publish a root-only
canonical selection last after verifying the complete sealed v2 bundle and
enforcing immutable provenance. Use no alias, no best-effort path discovery,
no automatic fallback to v1. A deliberate rollback selects the exact old v1
launcher, verifier and matching policy under the same locks; it never rewrites
original evidence and it must revalidate pre-existing references. No production
writer or activation script is included in this draft.

Run offline: python3 -B -m unittest discover -s tests -p test_strix_custody_transition.py
and repeat with python3 -O -B. Successful fixtures do not constitute live
qualification or approval to change protected files.

The fixture driver `python3 -B -m tests.strix_custody_v1_gate_fixture /path/to/exact-custody-support-checkout` exercises the actual v1 checks with throwaway files. It requires `ca221100fa41117f9d8e1b98b05acef885b0e7ff`, which contains the genuine protected custody and State reservation code. It validates the same bytes through both paths, verifies rejection of an alternative dispatcher and alias, and uses the genuine fixture receipt for the v2 data-only comparison. Root ownership and immutable operations are represented through the existing test-only seams. No guest is launched. Repeat under `python3 -O -B`.

## Paired integration fixture

Use exact custody-support commit `07b2fdd7555c593e93c5eb57c02d60aacdaef547` (base `ca221100fa41117f9d8e1b98b05acef885b0e7ff`) and run `python3 -B -m tests.strix_custody_v2_gate_fixture /path/to/paired-support`, and again with `-O`. It matches two actual code entrypoints with one disposable ledger, scope, selector and original sealed receipt. Tests prove valid exact evidence and reject missing files, changed selector, a separate otherwise valid selector between checks, wrong repository/run/attempt/workflow/head/job, an alias and an extra serial slot. Returning to v1 is explicit and verifies the original attested dispatcher only.
