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

[Capacity investigation #76](https://github.com/newdarwindev/runspindle-platform/issues/76)
