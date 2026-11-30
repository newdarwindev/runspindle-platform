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

The older [single-check run](https://github.com/newdarwindev/runspindle-platform/actions/runs/43697424392)
does not cover the present partition graph, and the latest
[ordinary main run at the time of review](https://github.com/newdarwindev/runspindle-platform/actions/runs/46063838288)
was canceled. In this revision the `mutation_2` contract is unqualified
Linux ARM64; timing output must not turn it into an accepted check.
The [existing verified input cache](CACHED_INPUTS.md) remains unchanged.
Compare cold and warm only with matched jobs and actual restoration and
population costs; no timing or cache speedup is claimed here.
