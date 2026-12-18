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

## Read-only Strix shadow collection

**No service hook is enabled or included.** The incumbent inbox stores its
complete GitHub observation cache only in process; the older status file is
not a release-bound queue snapshot. The active coordinator's source is
included in a signed immutable release. Even a disabled emission hook changes
signed bytes and is a separate reviewed release. Do not change those files
in place or scrape credentials or process memory.

From a scratch checkout on the already authorized `kali-strix1`, a no-install
shadow read can run as the unprivileged operator only if its existing Python
can read the verified release and already provides `cryptography`
(Ed25519); optional existing PyYAML enables literal workflow dependencies:

```text
python3 -B -m tools.runner_fleet.queue_collect /private/existing-github-cache.json
```

A caller may add `--output /private/scratch/queue-snapshot-v1.json` for a
private atomic handoff. There is no default live path or schedule. The
tool does not fetch GitHub data or read credentials. Its input file is a
bounded envelope (1 MiB, 500 rows):

- `schema_version: 1`, `observed_at` in UTC whole seconds and
  `release_digest` from the selected release. Only use an existing
  authorized read flow tied to this snapshot time.
- `inventory_complete: true` only if the producer read all nonterminal
  statuses without incomplete pages or crossed attempts.
  `complete_repositories` is the sorted set of all covered repositories,
  including those with no runs; it must exactly match the signed inventory
  for a complete snapshot. Selected evidence remains a partial sample.
- `runs` contains one object per exact run and attempt: `run` (the Actions
  run response, including repository, head_repository, event, workflow ID,
  head ref/SHA and attempt), `job_pages` (Jobs REST pages with consistent
  total_count and exact job/run/attempt/checkout fields including runner_id),
  and optional `workflow_blob` plus its exact UTF-8 bytes as
  `workflow_source`. The latter must hash to the signed route's Git blob.
  Do not supply headers, tokens, logs, credential values or private inputs.

Acquisition reads the previously selected root-owned release, its detached
Ed25519 signature and independent selector witness, the digest-bound routes,
and the identity-matched read-only SQLite database. It samples four existing
systemd guest units before and after ledger readback and validates scope-bound
start/stop witness pairs where readable. Unavailable, changed or out-of-scope
observations never imply readiness. The verified workflow bytes supply only
literal dependency evidence. The collector does not assign a workload cause
from a generic GitHub failure. It can explain unmatched routes, waits and
obsolete tails, and independently observed execution/teardown where facts
match. It **never reports a job runnable from GitHub status/labels or free
physical slots alone**. Same-generation compatible-slot and admission facts
would require an independently approved signed service emission at the
existing decision seam. This change adds no installer, runtime entrypoint,
service, dispatch, admission or altered signature.

For independent replay, run with existing pinned PyYAML and cryptography to
exercise the dependency and signature fixtures rather than skip them:

```text
python3 -B -m unittest tests.test_ci_queue_snapshot tests.test_ci_queue_collect
python3 -O -B -m unittest tests.test_ci_queue_snapshot tests.test_ci_queue_collect
```

Replay covers main-push aggregate waits and canceled dependencies, a wrong
workflow blob or fork identity, unchanged read-only ledger bytes, independent
witness verification and no replaced snapshot on output error. This is not
evidence of a real deployment or activation.
