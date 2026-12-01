# Platform #59 runner review

This review supports the existing Platform #59 and runner lifecycle issue #15.
The branch carries the local quality fix from the #60 approach. The workflow
pins, partition inventory, required aggregate context and admission rules are
unchanged. A review of this document does not authorize a dispatch or enrollment.

| Decision | Evidence | Required next observation |
| --- | --- | --- |
| Route Platform's x64 jobs through the existing direct mechanism | [Legacy main](https://github.com/newdarwindev/runspindle-platform/actions/runs/46063838288) requested the five generic labels and all seven jobs were cancelled without assignment. The direct dispatcher rejects that label set. [Direct #59](https://github.com/newdarwindev/runspindle-platform/actions/runs/46064412143/attempts/2) received assignments. | Verify the exact workflow blob, ordinary push source, exact head, and run/attempt/job label before a bounded check of a reviewed revision. Reuse a queued or running equivalent. |
| Keep component selection on the qualified x64 image | #59 reported missing required Temporal coverage. [#60 component](https://github.com/newdarwindev/runspindle-platform/actions/runs/46618487926/job/142541699648) passed at `ab08a8aab94a31a83be80d78306497c98017b681` with guest stop, original retention and runner removal verified. This is a comparator for #59. | On the exact reviewed #59 candidate, require a fresh receipt for all five required Temporal tests and the other mandatory component checks. Use the prepared path and canonical launcher in the manifest. |
| Keep the ARM64 maintained-mutations partition blocked | `validation-partitions.json` declares `mutation_2` as `linux/arm64`, unqualified, with no image. The [#60 x64 attempt](https://github.com/newdarwindev/runspindle-platform/actions/runs/46618487926/job/142541699314) was assigned and rejected by the platform contract before the real workload. Teardown was verified. | Obtain an owner-authorized, digest-pinned Linux ARM64 guest and its locked workload closure. The guest must run `python3 tools/check_maintained_mutations.py` under the real partition contract. |
| Preserve the existing aggregate gate | The aggregate checks the exact source and run, per-partition platform, image pins, and required check coverage. It is an x64 aggregate even though one partition requires Linux ARM64. | Require every partition and teardown receipt, including the ARM64 outcome, before claiming aggregate qualification. |

## Review boundary for ARM64

The configured Lima Linux ARM64 and Tart macOS ARM64 lanes share one Mac slot.
Only a qualified Linux guest can satisfy this partition. The Mac ledger records
ownership preparation while boot and live qualification remain blocked. See
[runner prerequisites](RUNNER_FLEET.md) and [Mac ledger status](MAC_LEDGER.md).

The owner action is to authorize a reviewed Linux ARM64 guest and toolchain
closure for one representative ordinary-event check. The review must identify
the exact image and controller/recipe/closure pins, its approved source and
ephemeral repository runner, host capacity and isolation evidence, and the
teardown receipt. The existing memory, OS, source, image and mandatory-test
checks apply. Merely changing a label cannot provide that evidence.

For x64, [#60 Rust](https://github.com/newdarwindev/runspindle-platform/actions/runs/46618487926/job/142541699723)
passed on the same exact head as its component job. Its receipt independently
verified admission while a peer slot was occupied, guest stop, original
retention and runner removal. Follow that ordinary run for remaining x64
partitions. The ARM64 failure and aggregate disposition remain separate.

The [#78/#79 rehearsal](https://github.com/newdarwindev/runspindle-platform/pull/79)
uses invented observations. The linked live receipts and the architecture-specific
requirements above cannot be satisfied by that fixture. Capacity measurements
belong in [#76](https://github.com/newdarwindev/runspindle-platform/issues/76)
and [#83](https://github.com/newdarwindev/runspindle-platform/pull/83).
