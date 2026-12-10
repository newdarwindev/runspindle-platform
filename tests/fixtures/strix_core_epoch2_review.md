# Epoch 2: bounded first automatic qualification, not a new fleet service

This is source review only. There is no watcher install, dispatch, or authority
in this branch. The ordinary b155cfb/00fcee coordinator and all unrelated
routes continue unchanged. The temporary operator supervisor uses the normal
approved FIFO/eligibility rule inside one frozen Core run, then stops after
one automatically selected existing mutation_4 job. It cannot schedule the
other eight or auth_2, and it does not prove persistent automatic fleet pickup.

## Frozen authority

- Repository ID 1456479093, workflow 417698608, admitted blob
  744358f5cf2653f7bb39d38323b9331271967e7d.
- Existing run 48514187992, attempt 1, head
  8fd353625fb7724ae0aadd4b6ff16a36b4b3c898, reviewed push branch.
- Nine-job successor selector exactly matches the reviewed scope. The
  temporary supervisor's independently fixed first and only job is
  validation / mutation_4, 149039842000. Wrong, missing or no-longer-first
  stops; no fallback or rerun. A separate approval could later qualify a
  continuing normal watcher, not this bounded supervisor.
- The prior one-shot claim is read with root-controlled SHA 271b181d...
  and is never altered. Only that exact auth_2 tuple is deferred. The root
  process sends exact checked bytes over the authenticated inherited channel,
  without making the root-only claim readable by the worker.
- One serial ordinary slot, 7 GiB, 1500 seconds, original runner profile,
  immutable v1 receipt/image, exact eight image pins and real archive checker.

## Additive staging map (requires action-time approval)

1. Review exact worker/support commits, freeze complete source-file hashes and
   normalized job/epoch packet, independently re-read current custody/manifest,
   original launcher and completed rollback evidence. Reverify canonical
   route, unassigned mutation_4 and nine-job roster, no active/uncertain
   reservation/guest, sufficient filesystems and pool, no existing epoch-2
   marker or activation. Stop on changes; never clear an existing claim.
2. Stage root-controlled exact worker tool tree below
   `/opt/runspindle-fleet/core-serial-epoch2/worker` and read-only support
   package `/opt/runspindle-fleet/tools/core_custody_epoch2`. Pin every staged
   file and trusted ancestor. It aliases only genuine installed v1 support
   modules from their original path, not from a v1 package copy or overlay.
3. Stage isolated verifiers and exact v2 State under
   `/opt/runspindle-fleet/custody-v2-epoch2`. Use the independently
   reviewed canonical request in
   `/var/lib/runspindle-fleet/images/dispatcher-transition-epoch2-approvals`.
   Verify and publish epoch 2 via the additive issuer under the same original
   exclusive custody lock and manager lock. It can only rename an absent
   `dispatcher-transition-epoch2` directory; do not unseal, replace, or look
   for active authority in the old `dispatcher-transition-v2` namespace.
4. Seal the epoch-2 activation and `core-serial-epoch2/plan.json` only after
   the same independent readback. Exact supervisor invocation is
   `/usr/bin/python3 -I -B /opt/runspindle-fleet/core-serial-epoch2/worker/tools/strix_core_epoch2_supervisor.py inspect <plan-sha256>`.
   No network or claim is made by inspect. A later, separately released
   `run-first <plan-sha256>` invokes the same account, allowlisted GitHub
   reads and standard archive checker. No new user/group/sudo/install rule,
   service, credential or network permission may be added. Systemd's ordinary
   service and old coordinator stay running unchanged.
5. Immediately revalidate idle/capacity and queued exact claim. The privileged
   supervisor records the unique root-owned, no-follow, no-replace
   `automatic-first-consumed.json` only after the real reduced-UID startup,
   selected activation and normal FIFO checks and before launching. It has
   no second loop. The root supervisor lock serializes this supervisor and
   original fleet locks independently serialize the VM. If either races,
   fails or is uncertain, do not retry or rotate the marker.

## Evidence and withdrawal

Verify exact GitHub runner assignment and result; independently verify guest
exit, deregistration, empty active ledger, destroyed row with released image
reference and sealed archive receipt. No next job is allowed under this
packet. On failed/no-start attempt, confirm no runner, guest or exact ledger
reservation. Stop and do not withdraw while anything is active or uncertain.
With original rollback proof, move only the epoch-2 activation to previously
absent same-epoch evidence and reseal identical bytes. Preserve the old claim,
new consumed marker, old activation evidence, receipts, job/teardown evidence,
source trees, original v1 seal, and unchanged ordinary service. Never overwrite
or reuse any epoch namespace during this withdrawal.

## Reproducing the isolated proof

`strix_core_epoch2_chroot.py` extends the normal serial fixture with the
fixed production-shaped epoch-2 absolute names, actual read-only supervisor
inspect, and disjoint revocation. Use the same private root marker, process
and network isolation requirements as the epoch-1 fixture. Supply copies of
the new worker tree at the epoch-2 worker root, old installed v1 support from
its exact Git object, and the additive epoch-2 support package alongside it.
Its v2 validator/State copies go in the epoch-2 source directory, never in the
original runner-fleet directory. Supply the frozen local readbacks, preserved
root-only one-shot claim, and pinned archive/writer sources as fixture copies.
Do not import the kernel or run it on host fleet paths.

Observed acceptance: real protected epoch-2 bundle publish; CLI inspect pass;
auto-pick 149039842000; actual reduced-UID imports and two exact image-policy
observations; one synthetic physical SQLite reservation; old claimed auth_2
and unverified retention fail closed; real sealed archive check and released
fixture row; original v1 readback and old epoch evidence preserved; no active
selector after scratch-only withdrawal. No QEMU or GitHub API is launched.

## Source-only successor: proof before claim on shared manager lock

An idle database is not lock ownership. A normal watcher may acquire
`manager.lock` for cleanup or candidate checks without leaving an active row.
The temporary supervisor's own lock is a different inode. The previous
production E2 marker remains spent and must never be cleared or reissued.

The draft successor makes the same worker acquire and keep the original
custody→manager lock, then pause before resource admission. Linux
`SCM_CREDENTIALS` binds the request to the supervisor's actual reduced child;
the supervisor checks reviewed device/inode ownership and its exact
WRITE/FLOCK entry in `/proc/locks`. Only then does it write the durable
no-replace marker and acknowledge over the private socket. No parent lock
is handed to the worker, no lock is released and reacquired between proof
and admission, and there is no retry. A child exit visible before kernel ownership verification, contention, or
the wrong PID/inode leaves the marker absent. There is no atomic operation
spanning the kernel observation, process death and durable file creation.
If the child dies after the supervisor verifies ownership but before the
marker or acknowledgement, the supervisor may still write the marker. If
it does, preserve it as spent even if no worker received the acknowledgement.
Without acknowledgement the worker must not admit a guest.

The source tests use real independent processes, kernel credentials and
scratch FLOCKs (a competing lock rejects before claim; a genuine live holder
receives one acknowledgement; nonholder and stale identity fail). This
draft is not an installer or a renewed production authority. Its new worker
source and reviewed manager-lock identity would require separately qualified
protected custody and a new explicit release; it cannot replace E2.
