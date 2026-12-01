# Strix runner capacity investigation

On December 1, 2026 at 07:53 UTC, a read-only review matched the Strix resource ledger to GitHub job receipts. The direct runner's service working directory was a clean checkout at local revision `1ff93389f737d4f6ba124758c83c4f7084a4773a`. Its helper budgets 25 GiB per ordinary guest, another 2 GiB per larger guest, and 21.75 GiB shared. The shared allowance covers 4 GiB for compression, 2 GiB for other writes and 15.75 GiB of remaining space. RAM, root filesystem reserve and pool metadata are separate admission checks.

| Occupancy after admission | Current disk floor | Measured evidence | Proposal |
| --- | ---: | --- | --- |
| One ordinary 24 GiB guest | 46.75 GiB | 506 assigned-job receipts at this floor with zero prior occupants. An earlier 24 GiB Core guest peaked at 6.892 GiB allocated guest files. | Retain 46.75 GiB. One job's peak cannot bound all jobs. |
| Two ordinary 24 GiB guests | 71.75 GiB | 55 assigned-job receipts with a peer at the older 72 GiB floor. The Nov 23 live sample overlapped two ordinary guests for about 60 seconds. | Retain 71.75 GiB. Simultaneous per-guest peak is unmeasured. |
| One 26 GiB Core guest | 48.75 GiB | One size-explicit large guest. Peak allocated guest files were 6.095 GiB at the earlier 49 GiB admission floor. | Retain 48.75 GiB. |
| One ordinary and one large guest | 73.75 GiB | An ordinary guest was admitted alongside the large guest at the earlier 74 GiB floor. | Retain 73.75 GiB. |
| Two 26 GiB guests | 75.75 GiB | No pair in the size-explicit receipts. | Retain 75.75 GiB and keep the live pair unqualified. |

Counts include only assigned jobs with explicit capacity receipts and the named floor. Admissions from different deployed revisions have different floors. Missing size evidence cannot establish that a job used the larger seed. QEMU full-allocation measurements (24.004 and 26.004 GiB), fleet/pool observations and retained guest files measure different things. The table uses the [Nov 23 rollout and measurement receipts](https://github.com/newdarwindev/runspindle-platform/issues/76#issuecomment-7093709823) for earlier observations.

## Assigned cancellation and cleanup

[Mutation job 141204974552](https://github.com/newdarwindev/runspindle/actions/runs/46217556433/job/141204974552) ran on GitHub runner 398 from 02:50:13 to 02:50:41 UTC on November 29. GitHub reported cancellation. The matching host receipt recorded one 24 GiB guest with zero occupied slots at admission. The fleet filesystem had 46.782 GiB free, the pool had 46.800 GiB free, pool metadata was 5.115% used, root had 30.797 GiB free and available RAM was 23.190 GiB. The measured disk reserve was 46.750 GiB.

The host recorded verified guest stop, original retention and runner registration removal. Reclaimed bytes were unmeasured. Fourteen assigned-job ledger receipts recorded cancellation, ten with explicit capacity receipts for a 24 GiB guest. This specific GitHub cross-check verifies one assigned cancellation.

## Boundaries and follow-up

At 74.01 GiB on both disk legs, the ordinary singleton, ordinary pair, large singleton and mixed pair clear their numerical floors. The large pair defers. Actual admission also requires sufficient RAM, root reserve, safe pool metadata, an eligible job and a free slot. Equality passes the applicable disk floor and either leg below the floor defers. Unknown capacity defers. Increasing space on a different filesystem sharing the same constrained thin pool may leave the pool gate binding.

Retain the existing thresholds and rollback material. The remaining live evidence is two concurrent large guests, matched per-phase peak measurements, and reclaimed bytes where separately measured. The next independently authorized ordinary run can join its GitHub job ID and runner ID to the resource receipt, record fleet and pool free space at admission, runtime minimum and cleanup, and confirm that original retention, guest stop and deregistration succeeded. A rollback after any separately approved policy change should drain active jobs and restore the pinned manager and matching service settings from the prior rollout.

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
