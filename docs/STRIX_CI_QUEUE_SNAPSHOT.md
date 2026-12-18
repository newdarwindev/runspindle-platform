# Strix CI queue snapshot v1

Status: source-only operator read model and synthetic replay tests. No live
collector, dashboard activation, scheduling or host changes are included.

Today GitHub can show a queued job that the signed Strix service cannot accept,
or a single final aggregate running after its dependencies release their slots.
The snapshot keeps job disposition, physical occupancy and teardown separate.
It neither decides runner admission nor overrides it.

## One observation in, one projection out

Execute `python3 -m tools.runner_fleet.queue_snapshot observation.json` to write
one JSON record to stdout. Add `--output /private/path/queue-snapshot-v1.json`
to atomically replace a caller-owned 0600 file. There is no default output path,
polling, service, network request, credential, GitHub mutation, or VM action.
The exporter must use a file separate from its input; a failed write or invalid
input leaves the previous output intact, and consumers must honor its expiry.

A caller supplies a point-in-time normalized JSON object with
`schema_version: 1`, `observed_at` (UTC whole seconds), `sources_complete`,
`slots` (four rows with IDs 0–3 and state `free`, `active` or
`quarantined`), and `jobs` (up to 500). Set `sources_complete: true` only
after an existing authorized adapter verifies complete, mutually consistent
GitHub, signed route, dependency, admission and slot evidence. A pagination
error, crossed attempt boundary or uncertain ownership is not completeness.
The exporter does not verify that a caller actually did this and must never be
used as the authority for action. An eventual adapter should consume sanitized
read-only facts and must not alter release, routes or credentials.

A job row includes `repository`, `workflow_id`, `head_sha`, `run_id`,
`attempt`, `job_id`, a sanitized `name`, `github_state`, and optional
`github_conclusion`. An authorized adapter attests `identity_verified` from
the exact tuple, `route` (`matched`/`unmatched`/`unknown`),
`dependencies` (`ready`/`waiting`/`invalid`/`unknown`),
`admission` (`eligible`/`held`/`unknown`) and
`compatible_free_slot_ids` (an exact set; absent means unknown, empty means
zero). Mark `aggregate` only for a verified aggregate; `invalid` means exact
terminal unsuccessful prerequisite, not merely missing evidence.
`execution_verified` attests the exact active execution.
`workload_failure_verified` means the workload, not transport or cleanup,
caused the GitHub failure. `teardown` is independently verified, pending,
unknown, or not applicable and must not be inferred from GitHub success.
All names must contain only public-safe metadata; raw logs, credentials,
customer data and receipt contents are not input fields.

The output supplies `schema_version`, `observed_at`, `generated_at`,
`freshness`, separate `slots` counters, `runnable`, visible `rows`, and
disposition `counts`. Consumers must re-evaluate staleness as wall-clock time
advances, even if the exporter produced a fresh snapshot. A snapshot sampled
more than 60 seconds ago by default, from the future, or without complete
sources makes live counts and runnable count unknown. Visible rows say why
rather than replaying old positives. The private drilldown URL is generated
only from the canonical repository and exact run/job IDs. No operator action
should be added to the consumer here.

## Replay cases

- Four prerequisite successes and one verified running aggregate yield
  `1 active / 4 configured · 3 free · 0 runnable`. This is not an outage.
- Component GitHub failure plus verified workload failure and teardown
  produces separate `workload_failed` and `verified` values.
- A queued workflow with no signed route is `unmatched_route`; a queued
  aggregate with an exact terminal unsuccessful prerequisite is
  `obsolete_tail`. Neither enters runnable.
- A verified eligible job with zero compatible free slots is
  `capacity_wait`; genuinely unavailable evidence is `unknown`.

`python3 -B -m unittest tests.test_ci_queue_snapshot` qualifies these synthetic
contracts only. If a later dashboard is wrong, disable or remove its reader;
rollback does not stop guests, clear claims, alter checks or release slots.
