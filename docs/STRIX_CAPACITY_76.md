# Strix runner capacity investigation

On December 1, 2026 at 07:53 UTC, a read-only review matched the Strix resource ledger to GitHub job receipts. The direct runner's service working directory was a clean checkout at local revision `1ff93389f737d4f6ba124758c83c4f7084a4773a`. Its helper budgets 25 GiB per ordinary guest, another 2 GiB per larger guest, and 21.75 GiB shared. The shared allowance covers 4 GiB for compression, 2 GiB for other writes and 15.75 GiB of remaining space. RAM, root filesystem reserve and pool metadata are separate admission checks.

Each row budgets free space on **both** the fleet filesystem and thin-pool
data before admitting the guest. The smaller reading governs. The required
headroom is the configured full-growth budget. The proposed floor is what
this investigation supports retaining.

| Occupancy after admission | Current floor, GiB | Observed peak and confidence | Required headroom, GiB | Proposed floor, GiB | Spare at 74.01 GiB on both legs |
| --- | ---: | --- | --- | ---: | ---: |
| First ordinary (24 GiB) | 46.75 | Earlier Core job peaked at 6.892 GiB in allocated guest files. The December ledger contains 548 singleton receipts at this floor. Coverage is stronger for admission than for phase-specific peaks. | 25 guest + 21.75 shared | 46.75 | +27.26 |
| Two ordinary (24 + 24 GiB) | 71.75 | The December pair below produced a 0.981 GiB **aggregate overlay** peak in a fully overlapped minute. Twenty-eight assigned admissions at this floor reported a peer. Separate full-run disk peaks are unknown. | 25 + 25 guest + 21.75 shared | 71.75 | +2.26 |
| First larger Core seed (26 GiB) | 48.75 | One size-explicit earlier run peaked at 6.095 GiB in guest-owned files at the previous 49 GiB floor. | 27 guest + 21.75 shared | 48.75 | +25.26 |
| Mixed (24 + 26 GiB) | 73.75 | A 24 GiB guest was admitted while the 26 GiB Core guest was active at the previous 74 GiB floor. The simultaneous maximum for the pair is unknown. | 25 + 27 guest + 21.75 shared | 73.75 | +0.26 |
| Two larger Core seeds (26 + 26 GiB) | 75.75 | No live size-explicit pair. Boundary fixtures cover the numerical reserve. | 27 + 27 guest + 21.75 shared | 75.75 | −1.74 |
| Third ordinary under expanded scheduling | 99.00 | The November rollout observed deferral at this guard. Three-guest phase peaks and reliable pickup at the boundary remain unqualified. | 3 × 25 guest + 24 shared for this route | 99.00 | −24.99 |

QEMU's fully allocated disk estimates were 24.004 and 26.004 GiB. The
per-guest allowances also cover format overhead, seed and serial output. A
sparse overlay can occupy far less while the job runs. Stopped overlays are
renamed on the same mount, and later compression can coexist with the
retained original. Base images, caches and previously retained artifacts
already consume space when admission reads the filesystem and pool. Charge
their additional growth once. The largest earlier sampled 25-minute pool
drop without guest overlays was 1.689 GiB. Its scope and duration limit the
inference about background writes. Cold/warm classification and per-guest
peaks for every phase remain unknown. [November rollout and sizing receipts](https://github.com/newdarwindev/runspindle-platform/issues/76#issuecomment-7093709823)

## Assigned cancellation and cleanup

[Mutation job 141204974552](https://github.com/newdarwindev/runspindle/actions/runs/46217556433/job/141204974552) ran on GitHub runner 398 from 02:50:13 to 02:50:41 UTC on November 29. GitHub reported cancellation. The matching host receipt recorded one 24 GiB guest with zero occupied slots at admission. The fleet filesystem had 46.782 GiB free, the pool had 46.800 GiB free, pool metadata was 5.115% used, root had 30.797 GiB free and available RAM was 23.190 GiB. The measured disk reserve was 46.750 GiB.

The host recorded verified guest stop, original retention and runner registration removal. Reclaimed bytes were unmeasured. Fourteen assigned-job ledger receipts recorded cancellation, ten with explicit capacity receipts for a 24 GiB guest. This specific GitHub cross-check verifies one assigned cancellation.

## Boundaries and follow-up

At 74.01 GiB, the table shows the ordinary, single-larger and mixed budgets
can fit. A second eligible larger **seed** cannot fit. The deployed picker
can still select a 24 GiB guest when that profile and all other checks pass.
The original observation gave the fleet reading; actual pickup also depends
on pool data free, metadata strictly below 80%, at least 30 GiB root free,
a matching route/slot and available RAM. The first guest requires at least
13 GiB available RAM. Parallel admission checks the new guest's limit,
unused peer entitlement and the 2 GiB host RAM reserve. Equality passes
the disk floor; a one-byte shortfall on either leg defers that profile.
The historical 59 deferrals cannot identify the cause of any particular
unassigned job. [Original observation and investigation criteria](https://github.com/newdarwindev/runspindle-platform/issues/76)

**Decision for job pickup.** Retain the measured policy. The separate
first-slot floor already allows ordinary pickup between 46.75 and 71.75
GiB when the other checks pass. Retaining the current floors introduces no
additional pickup improvement. At 74.01 GiB on both legs, a large-pair disk
budget would need at least another 1.74 GiB available on each limiting leg.
Capping reclaimable writes or moving verified working data to independent
storage could increase that margin. Moving data to a different mount over
the same constrained pool can leave the pool gate binding. Adding known
physical capacity on the constrained device increases headroom without
weakening admission. The earlier snapshot reported zero unallocated VG
extents. Existing cache, original-retention and rollback material require
their own preservation checks before any separately authorized storage
change. [Storage options and prior measurements](https://github.com/newdarwindev/runspindle-platform/issues/76#issuecomment-7081185819)

**Local fail-closed verification.** Four existing routing tests ran locally
from a read-only archive of deployed Git revision
`8fe5d0511639fcbcc910c810d30b33463b53fe79`. They exercised both storage
legs at each occupancy, RAM/root/metadata/larger-peer guards, missing
measurements and the expanded light slot. All passed. A separate fixture
replay called the same admission helper for the six rows above. Each row
checked equal legs at the floor, one byte below on each leg independently,
one leg above while the other equaled the floor, and 74.01 GiB on both.
All 30 comparisons matched the table. Both checks used mocked observations.
The four existing cases can be replayed in an isolated checkout of that
exact deployed revision.

```sh
PYTHONPATH=.:tests python3 -m unittest \
  test_direct_routing.DirectRoutingTest.test_admission_checks_both_storage_legs_at_each_occupancy \
  test_direct_routing.DirectRoutingTest.test_admission_preserves_root_ram_metadata_and_large_peer_reserves \
  test_direct_routing.DirectRoutingTest.test_missing_capacity_measurements_defer_at_either_occupancy \
  test_direct_routing.DirectRoutingTest.test_light_slot_uses_two_guest_reserve_until_admitting_a_third
```

**Reversible verification plan.** Retaining the current floors requires no
deployment. For any separately approved change, preserve the exact active
checkout, service overrides, routes, feature flags and rollback image or
archive digests together. Drain new admissions and wait for verified guest
stop, retention and deregistration; record the fleet mount identity, pool
data/metadata, root free and RAM before switching the pinned override.
After clean preflight, verify assignment of the next authorized job against
its GitHub run/job and runner IDs, the selected profile, slot, actual peers
and admission receipt. Sample pre-admission, startup, runtime, guest stop,
retention/compression and verified cleanup, preserving missing attribution.
Drain and restore the saved revision **and** matching configuration if the
mount identity changes, capacity is unavailable, a reserve is crossed,
assignment differs, or any cleanup step is unverified. Recheck storage and
registration state before resuming admission. [Prior rollout and rollback evidence](https://github.com/newdarwindev/runspindle-platform/issues/76#issuecomment-7093709823)

## December 1 follow-up on concurrent ordinary guests

A read-only ledger snapshot through 10:42:11 UTC contains 861 resource records
with structured admission receipts. Of the 835 with both a GitHub job ID and
runner ID, 834 specify 24 GiB and one specifies 26 GiB. The single larger
guest was the previously identified November 23 Core run. At the current
71.75 GiB floor, 28 size-explicit ordinary admissions recorded an occupied
peer. A peer's slot number alone does not identify its disk profile. Twenty-six
resource records lacked the assigned job and runner ID pair used in these
counts. [Larger Core job](https://github.com/newdarwindev/runspindle-core/actions/runs/44815304572/job/137528373790)

Two same-policy ordinary jobs actually ran together for 132 seconds, from
10:34:12 through 10:36:24 UTC. GitHub confirmed both runner IDs, intervals
and successful conclusions. Tether's admission named slot 0, where the
composition job was already running. Both received the 71.75 GiB floor.

| Run | Slot / runner | Fleet / pool free at admission, GiB | Available RAM at admission / peak guest memory, GiB | Verified host cleanup |
| --- | --- | --- | --- | --- |
| [Composition](https://github.com/newdarwindev/runspindle/actions/runs/46611194105/job/142516581724) | 0 / 578 | 82.229 / 75.560 | 23.903 / 1.837 | 10:36:43 UTC |
| [Tether](https://github.com/newdarwindev/runspindle-tether/actions/runs/46625806101/job/142567082686) | 1 / 352 | 83.035 / 76.364 | 22.453 / 2.069 | 10:38:47 UTC |

The storage observer's complete reporting interval from 10:34:54 to 10:35:54
fell within the two GitHub runtimes. Its observed aggregate guest-overlay
peak was 0.981 GiB. The fleet filesystem and pool free-space minima for that
interval were 82.889 and 76.217 GiB respectively. Thin-pool metadata usage
at the final observation was 4.843%. The 10:38:54 observation, after both
teardowns, recorded 0.214 GiB in aggregate guest overlays, 82.841 GiB free
on the fleet filesystem and 76.168 GiB free in the pool. These are host-wide
samples during continuing CI. They cannot assign disk writes or reclaimed
bytes to either guest. Both receipts independently verify guest stop,
original retention and runner removal. Both leave reclaimed bytes unknown.

The active manager started at 10:11:50 UTC. Its systemd preflight required
a clean checkout at `8fe5d0511639fcbcc910c810d30b33463b53fe79`. The checked
working directory still had that revision and a clean status. The loaded
entry point was `tools.strix_pilot watch --routes`. Its source SHA-256 was
`23bf9f5227240645b4ad2d6fc42c39da0e59a02433d4efbcacbdcac7574fb6eb`;
the 17-entry route file SHA-256 was
`d2b9770c8a8ae5328d5e02f49d858e8f6817eacf385393db51006f06760edcf4`.
The light-slot and compact-profile flags were present. The helper retained
the 25 GiB per ordinary guest, 21.75 GiB shared and 2 GiB larger guest
allowances, 30 GiB root reserve and separate memory admission. The larger
disk is limited to the eligible Core `validation / rust` job on two
allowlisted heads, with the compact profile, batch mode and sufficient disk
space. Ordinary traffic on other routes cannot qualify a two-large-guest
pair.

Retain the existing floors. This interval adds an observed ordinary pair
and a fleet-wide allocation peak under the currently deployed policy. The
ledger still lacks two overlapping 26 GiB GitHub assignments, separate
per-guest disk phase peaks and attributable reclaimed-byte measurements.

[Capacity investigation #76](https://github.com/newdarwindev/runspindle-platform/issues/76)

The issue's written investigation criteria permit a missing measurement to
be reported with its confidence. The owner subsequently directed that the
issue stay open with the measured floors. The ordinary overlap above adds
evidence for that class. It supplies neither a two-large-guest observation
nor an owner decision to lift the hold. [November owner direction](https://github.com/newdarwindev/runspindle-platform/issues/76#issuecomment-7081185819) · [December owner direction](https://github.com/newdarwindev/runspindle-platform/issues/76#issuecomment-7308317886)
