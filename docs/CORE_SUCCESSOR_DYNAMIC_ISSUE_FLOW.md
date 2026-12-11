# One protected E4 issue-only operation

The proposed immutable, independently reviewed source package is
/opt/runspindle-fleet/core-successor-epoch4-code/issue-flow. The trusted
outer workflow authenticates the original person and action in their
original conversation before creating the separately reviewed root-owned
0400 immutable /opt/runspindle-fleet/core-successor-epoch4-owner-issue.json.
Neither this code, a fresh preview, nor the receipt's self-hash can
authenticate that person. The detached original action fingerprint and
receipt SHA are supplied only by that independent workflow.

Only after that verified scope, the exact command is:

    env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -S -B \
      /opt/runspindle-fleet/core-successor-epoch4-code/issue-flow/issue_flow.py \
      CONTEXT_SHA256 SOURCE_SHA256 OWNER_RECEIPT_SHA256 ORIGINAL_ACTION_SHA256

It freshly previews exact native readiness and read-only GitHub, then
checks the unchanged stable scope and 60/30-second time bounds before
any private write. It uses exclusive creation for one new private 0700
namespace, six exact private issuer roles, publisher lock and reviewed
authority/wire leaves. Each authority leaf is sealed immutable. It
invokes the existing issue-only command exactly once, measures the expected
escrow bytes independently, and seals and reads back the root-owned 0400
escrow. No claim directory, selector, activation, launch approval, runner,
or job is created. If an authority path already exists or an attempt is
uncertain, preserve the state and reconcile; never overwrite or retry.
This source was not invoked in the development task, even for a dry run.

## Later selector and activation: separate approval and action

1. Independently read back the newly sealed exact issue-only escrow,
   original v1 media/custody and E3 selector/markers, and current still
   unassigned first quality. Preserve prior epochs and ordinary services.
2. Obtain different exact action-time launch approval. Canonical file
   /opt/runspindle-fleet/core-successor-epoch4/approvals/first-launch-approval.json
   is separate immutable root:root 0400, kind
   external-core-successor-first-quality-launch, integer generation 4,
   exact job ID/name and scope (repository, run, attempt, head, workflow
   blob, image SHA), escrow SHA, staged worker manifest SHA, interpreter
   SHA, prior spent-marker SHA, and the fixed one-slot 7 GiB/1500s guard.
   Seal the exact staged worker manifest as approvals/imports.json.
3. Under separately approved native custody, in the new
   /var/lib/runspindle-fleet/images/dispatcher-transition-epoch4 only,
   create writer-policy.json with original canonical policy changing
   just dispatcher and State participant SHAs. Preserve the original v1
   policy, receipt, image/directory/manifest/lock identities and boundary.
   Write the reviewed canonical v2 record (epoch 4,
   strix-ordinary-serial), named sha256-<record SHA>.json: it binds old
   receipt/dispatcher/writer, new dispatcher/verifier/writer, preserved
   identities and legacy boundary. Verifier SHA is the hash of the
   canonical pair of exact custody_transition_gate.py and
   custody_transition.py hashes. Publish selection.json last; it binds
   original receipt/dispatcher, exact new record, writer and verifier,
   unchanged E3 selector SHA and separate launch approval SHA. Its cohort
   is the exact repository/run/attempt/workflow ID/head plus the one
   quality job. Each native leaf is new root:existing-fleet-group 0440
   immutable with exact independent native bundle readback. Do not alter
   the existing v1 policy or the E3 selector.
4. Independently seal root:root 0400 immutable
   /opt/runspindle-fleet/core-successor-epoch4/worker-activation.json
   carrying kind external-core-successor-versioned-binding, generation
   4, old/new selector SHA, approval SHA, request SHA, worker and State
   SHA, exact quality job ID and canonical ledger path. Request SHA hashes
   canonical action exact-first-quality-only, approval SHA, escrow SHA
   and scope containing the entire bound launch approval object.
   Activation stays outside the worker code closure. The already verified
   separate memfd and root-peer channel carry it only in actual launch.
5. Prepare independently verified approvals/stop-policy.json,
   approvals/readiness-report.json, and approvals/launch-invocation.json
   and an empty root-only 0700 claims directory for the separately
   reviewed launch-startup invocation. Freshly recheck locks, queue,
   custody and heap/storage before the exact separately approved launch.
   Keep all authority/evidence if failure or uncertainty; never retry
   or select a fallback. The issue-flow executable does none of this.
