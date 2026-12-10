# Write-once ordinary Strix image qualification

This preparation is for ordinary direct validation only. The Platform alternate
smoke, guest-profile limits, workflow/head identity and eight image pins are
unchanged. Local fixtures do not demonstrate a real boot or automatic pickup.

The protected stager can publish one new digest-addressed image, its exact
manifest, and an immutable qualification receipt into the separate ordinary
generation directory. It uses the same attested custody lock as reserve,
archive and prune; it checks the installed archive adapter and service
entrypoint, drains guest processes, and opens the canonical ledger read-only.
The last-published receipt binds the directory and artifact identities, the
manifest digest, and the exact writer policy and lock inode. No legacy alias is
redirected. An interrupted publication keeps its files and fails admission; do
not overwrite or remove it to retry.

The root-owned receipt identifies the already destroyed, namespace-disjoint
historical cohort by a count, creation boundary and hash of resource identities.
Ordinary admission rejects added or missing legacy IDs, changed creation times,
a non-destroyed legacy row, or any legacy reference to the new namespace.
Current records still go through the full existing reference verifier.
Historical records are not relabeled as audited or released. Archive and prune
continue to evaluate the full ledger under their existing rules. The new path is
not a supported prune target.

## Before an operator-approved live qualification

1. Verify no guest or queued in-flight mutation owns a slot. Verify the exact
   support, dispatcher and installed helper revisions, writer adapter, service
   entrypoints, lock inode, permitted directory ownership, and donor/manifest
   immutable custody. Compare the installed manifest to all eight pins and
   inspect the donor as a standalone qcow2. Do not stage a substitute or accept a
   mutable donor.
2. Verify filesystem and physical thin-pool headroom, including a safe staging
   and one-guest reserve. Publish the new digest-addressed generation once.
   Re-read the installed bytes, manifest, receipt and permissions before enabling
   the ordinary launcher. If any step fails, stop and preserve the evidence.
3. With separate authorization, use one bounded offline boot, then observe a
   fresh eligible ordinary Root event through automatic assignment, all required
   checks and teardown. A live service, hosted check or alternate smoke is not
   ordinary acceptance. Rollback restores the prior blocked configuration without
   changing old evidence or removing the newly staged image.
