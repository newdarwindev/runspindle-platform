# Reading CI partition timing

Existing jobs that pass `--output` to `tools/partition_validation.py` emit one
`partition_timing` JSON line on stderr after writing the normal gate receipt.
The required checks, aggregate input, receiver binding, and receipt format
are unchanged. No raw check output or diagnostics are included.

- `binding_ms`: time inside the CLI from argument parsing to the start of
  the partition body, including manifest, instance/image and source checks.
- `body_ms`: wall time inside the existing partition receipt body, including
  its preflight, input fingerprinting and checks.
- `configured_checks[].elapsed_ms`: wall time already measured by the
  check runner. An unavailable measurement is `null`, not a zero-duration hit.
  The timing excludes receipt encoding/output and the CI job's checkout,
  queue, runner setup and post-job teardown.

Use exact head, workflow/event, runner architecture/image and matching
partition when comparing existing runs. Read job timestamps separately and
keep summed job time distinct from end-to-end elapsed time. These values
do not prove a cache hit, an eligible candidate, or any speedup.

## Verified partitioned x64 baseline

These are ordinary `main` pushes. Each linked component job emitted the v1
timing record. Milliseconds are the values reported by the job, not estimates.

| Exact Strix component job | Binding | Body | Python tests | Shared / native fixture checks |
| --- | ---: | ---: | ---: | ---: |
| [003fdbc](https://github.com/newdarwindev/runspindle-platform/actions/runs/47515319238/job/145659435517) | 5 | 82,325 | 82,102 | 64 / 54 |
| [52568e2](https://github.com/newdarwindev/runspindle-platform/actions/runs/47539172133/job/145733320240) | 7 | 65,405 | 65,229 | 44 / 38 |
| [da937c5](https://github.com/newdarwindev/runspindle-platform/actions/runs/47544543972/job/145750097102) | 29 | 83,643 | 83,466 | 51 / 56 |

`distributable-build` was reported with a null duration in all three, not
as a cache hit. Python tests account for over 99% of the measured component
body in each sample. These are different commits and not a cold/warm
comparison. The [existing input cache](CACHED_INPUTS.md) stays unchanged.
Profile the canonical Python suite on the same source and guest first;
if a separate deterministic setup phase is costly, measure both restore
and population against a fresh run before adding a cache. Always execute
all required tests and generate fresh receipts.

The earlier [single-check run](https://github.com/newdarwindev/runspindle-platform/actions/runs/43697424392)
is historical, not a partitioned comparison. These records establish
neither ARM64 qualification nor queue or guest lifecycle improvements.
