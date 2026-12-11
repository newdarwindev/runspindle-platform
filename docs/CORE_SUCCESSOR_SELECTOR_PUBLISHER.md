# Exact E4 inactive selector and activation publisher

Proposed protected package: selector-publisher/selector_once.py and its
root-owned immutable evidence-only context beside the already verified
worker/controller/launch/startup/issue trees, under the existing E4 code
root. The context pins only the exact separate launch-startup source and
context; the publisher reuses its source-closure bootstrap **only** and
never invokes launch, issue, or a runner. No existing staged bytes change.

The separate future private product folder must have a verified immutable
already-issued escrow and an independently pinned approvals/selector-evidence.json
containing version, exact context SHA, namespace/worker inode identities,
exact first quality job, escrow SHA, original v1 receipt SHA, previous
immutable E3 selector SHA and independently verified E3 spent-marker SHA.
This evidence file does not authorize anything. No new selector, claim,
activation or launch-invocation may already be present.

    env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -S -B \
      /opt/runspindle-fleet/core-successor-epoch4-code/selector-publisher/selector_once.py \
      preview CONTEXT_SHA256 SOURCE_SHA256 EVIDENCE_SHA256

Read-only preview independently verifies native readiness, exact current
quality and existing sealed escrow, then prints only the deterministic
candidate artifact hashes and expected separate launch approval SHA, not
approval bytes. It takes shared custody only, writes no files and does not
require any release approval. Source/closure inputs are continuously
independent of the actual action-time docket.

The separate publish-inactive command adds PUBLICATION_SHA256 and requires
genuine independent action-time approval for publication, plus the actual
sealed first-launch-approval.json and existing exact imports.json, escrow
and evidence. The root-owned 0400 immutable selector-publication.json
binds the exact independently authenticated action kind, generation, private
context and evidence SHAs, stable actual separate launch approval SHA and
all four artifact digests. A preview, issue authority, escrow or hash does
not count as this approval. The expected launch approval must really
match the existing launcher validator. There is no launch-invocation.json
accepted on the publication path.

The publisher obtains fresh current native readiness, native exclusive
custody **first** with bounded lock acquisition, then the exact current
manager flock nonblocking. It reads the original immutable v1 receipt and
native writer policy and E3 selector/marker under both native locks,
preserves them unchanged, and binds the same sealed image/manifest and
native idle ledger. The candidate policy changes only dispatcher/State
participant SHAs. It writes the three new 0440 root:fleet-group immutable
leaves in a sibling 0750 inert temp directory, fsyncs and revalidates the
exact old evidence, worker, approval and snapshot; atomically
rename-noreplace to the new dispatcher-transition-epoch4 directory,
fsyncs the parent and verifies every sealed byte. Only then, with
the same current action-time evidence, it writes exactly one root-only
0400 immutable worker-activation.json in the private authority namespace
with exclusive creation and exact readback. Existing E1, E2 and E3 artifacts,
the ordinary service, and all claim and launch paths are untouched.

No retries or removal even if failure happens after the candidate is
published: preserve a partial result for independent reconciliation.
An inactive selector/activation is not a launch. Later actual one-job
launch requires the distinct independently approved launch invocation,
fresh native readiness and existing SCM/claim protocol.
