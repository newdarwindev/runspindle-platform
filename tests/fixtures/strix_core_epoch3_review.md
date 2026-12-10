# Epoch 3 candidate: exact new authority, same serial runner

**Source review only.** The epoch-2 lineage is not deployable. E2 consumed its
marker but hit a competing fleet manager lock before reservation. Preserve the
E1 and E2 markers, plan, selector, receipts and existing ordinary watcher.
The E3 code accepts the inspected E2 marker SHA-256
b07c598a1afe296472cbc06c14ab2eb8d28885738633a9a5aba48a36d8a3f391
solely as historical evidence. It grants no authority, creates no retry, and
cannot substitute for the exact new approved activation/plan. There is no
auth_2 attempt in this proposal.

## Candidate and scope

- Sole exact target: already existing validation / mutation_4, job
  149039842000, Core run 48514187992, attempt 1, head
  8fd353625fb7724ae0aadd4b6ff16a36b4b3c898, workflow 417698608, exact admitted
  blob 744358f5cf2653f7bb39d38323b9331271967e7d. Recheck queued and unassigned,
  original admitted route and selector, complete approved roster, and
  **no earlier ledger record for this job in any phase** at action time.
  If it is no longer first under the exact scope, stop. Different jobs or
  runs require a new binding and review, not a policy argument or fallback.
- Same existing 1 guest / 7 GiB / 25 minute isolation, unchanged v1 source,
  existing immutable image and eight pins, original host helper and archive
  checker, and original custody→manager→SQLite lock order.
- Exact prior consumed E1 claim, E2 marker and E2 selector remain read-only.
  E2 may have its existing sealed note; the E2 spent marker still forbids use.
  Do not delete an old activation just to make E3 look clear.

## Protected packet, not an authorization

1. Pin worker source, whole source closure, exact v1 live dispatcher and v1
   receipt, original lock device/inode/owner/group/mode, preserved E1/E2
   artifacts and SHA-256, immutable new request/selector/activation and
   exact target plan. All new paths must be absent, including new marker.
   A changed route, image, evidence or lock identity is a hard stop.
2. Only with separate owner authorization and protected action approval,
   stage reviewed root-owned copies under
   `/opt/runspindle-fleet/core-serial-epoch3/worker`,
   `/opt/runspindle-fleet/tools/core_custody_epoch3`, and
   `/opt/runspindle-fleet/custody-v2-epoch3`. The last directory gets the E3
   validators and reviewed v2 State. Seal the plan and stop before the issuer
   if staging-only scope was approved. The exact
   `.../strix_core_epoch3_supervisor.py inspect-staged <E3-plan-sha256>`
   reads the source/E1/E2/manager closure and refuses any E3 selector/bundle,
   activation, supervisor lock or marker; it does not publish or arm anything.
   Separately approved publication uses the E3 issuer, which sees the genuine installed
   v1 runtime under the existing custody and manager locks, publishes an
   absent-only **new** `images/dispatcher-transition-epoch3` from a sealed
   request in `images/dispatcher-transition-epoch3-approvals`, and never
   selects or alters E1/E2. Seal E3 `active-core-transition.json` and its
   plan. No persistent systemd service, changed watcher, or permission grant.
3. `/usr/bin/python3 -I -B /opt/runspindle-fleet/core-serial-epoch3/worker/tools/strix_core_epoch3_supervisor.py inspect <E3-plan-sha256>`
   must succeed and the new attempt marker must remain absent. Freshly
   observe exact queued/unassigned job, no prior ledger row, idle/capacity
   and correct unchanged authority again before any later action approval.
4. Only a separate action-time owner release can enable one `run-first`
   invocation of that exact immutable E3 plan. The real reduced UID1000
   child acquires and holds the existing manager lock and waits. The root
   parent authenticates its kernel credentials and the original file inode's
   WRITE/FLOCK entry in /proc/locks before writing the distinct no-replace
   `core-serial-epoch3/automatic-first-consumed.json`. No permission on
   old markers or locks changes. The same child continues on the same lock
   only after authenticated acknowledgment. No second discovery or rerun.
5. If contention/exit or false proof is visible at the kernel check, no
   marker is written. If the child exits between ownership check and
   durable write/acknowledgment, a marker can still be created; treat it
   as spent even when no runner started. Never clear or retry.

## Independent outcome and rollback

Check exact GitHub runner assignment and terminal result, stopped guest,
runner deregistration, durable destroyed/released row, and sealed teardown.
For a failed pre-start case require independent proof of unassigned job, no
exact ledger row, no guests, and idle/custody verification. With separately
approved safe withdrawal, move only new E3 activation to its unique sealed
retirement evidence, preserving any E3 marker and all old markers/bundles,
then reinspect ordinary service unchanged. Do not retire active or ambiguous
custody, force-clean, cancel, rerun, or claim the run succeeded without a real
terminal GitHub and teardown receipt.

## Tested limits

Offline tests call the genuine E3 supervisor and launch wrapper using distinct
real local supervisor/manager lock inodes, an actual subprocess and kernel
credentials. Only frozen readbacks and the child program are fixture seams:
contender yields no marker/ACK; actual holder gets exactly one; E1/E2 remain
byte-identical. Chroot tests exercised the packaged CLI with no activation,
sealed E3 activation, and withdrawal, with root-owned disposable copies of
historical artifacts. Separate Linux scratch tests exercise the new namespace
publisher. These do not qualify a live E3 guest, production Contents/API
readback or operating the real deployed watcher with E3; this branch is not
an installed or approved production packet.
