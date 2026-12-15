# Strix serial validation service

The existing direct service can run one selected release through
`tools/strix_ordinary/entry.py`. This implements the isolated local lane in
[desired intent](../specs/desired-intent.md) and the preserved inputs in
[the custody transition contract](STRIX_CUSTODY_TRANSITION_DRAFT.md). A checkout
alone grants no authority. The host owner must authorize the release and any
recovery decision before protected installation.

## Trust and release

A root-published selector identifies one immutable source tree, one digest,
one epoch and a public Ed25519 key. The domain-separated signature covers the
canonical manifest. It binds the service and verifier files, installed writers,
runtime, storage identity, approved workflow and partition revisions, slot
decision, ledger identity, exact predecessor, image and Core attempt. The
selector and release witness must agree. Never place host manifests, keys,
registration material or actual job evidence in the source repository.

The native custody lock, native state transaction and original image generation
remain authoritative. Under the same custody lock the worker and the reservation
transaction each verify the original generation, installed writers and measured
successor. They require matching transition evidence. No writer can be changed
by the dispatcher. Missing attestation, changed inputs or an active claim stop
admission. Keep a verified restore of the preceding launcher, source, unit and
dependencies. Roll back only while drained, with exclusive custody and the
original checks revalidated.

## Reconciliation

* Observe the configured repositories through the existing service. Require a
  complete protected main and PR read, current owner-controlled refs, approved
  workflow and partition bytes, a clean review state and an eligible open PR.
  Drafts are reevaluated on each pass. A new commit has a new identity.
* Record one intent per repository and head in the native database. Publish
  only a new single-segment `ci/*` ref pointing to those bytes. Reconcile an
  uncertain write against GitHub before further action. Never move a validation
  ref or equate an unrelated successful check with validation.
* Before assignment, verify the GitHub source, actor, attempt, job roster,
  dedicated label, head, PR and approval again. Reserve one exact job and name
  atomically. Check all eight ordinary image bindings in the guest. Configure
  one offline ephemeral runner, revalidate, then release its listener.
* Require the actual assignment and a terminal result. The independent root
  observer binds each VM to its slot owner, claim generation, boot, PID 1
  invocation and ordered start and stop events. Verify runner removal, disk
  disposal, released image references and sealed archive before any reuse.
  A failed result never qualifies. An uncertain stop consumes capacity.
* Qualify all Core jobs, then the exact Tether candidate, then the remaining
  eligible component and composition heads. Preserve existing auto-merge.
  A changing base or PR causes a fresh decision. A successful aggregate must
  come from the required GitHub Actions application on the exact tested head.

Use `--staged-inspect` for inactive custody and predecessor checks, `--check`
for selected release startup checks, and `--inspect` for a selected release
before the authorized Core attempt. Only `watch` can submit or run work.
The unit must enforce the build mount and preserve existing startup checks.
Tests in `tests/test_strix_serial_service.py` cover changed scope, duplicate
writes, stale approval, failed phases, guest bindings and mismatched receipts.
Host acceptance also requires the live job and independent cleanup records.
