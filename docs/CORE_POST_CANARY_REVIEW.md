# Offline post-canary review

This source-only contract checks a *finite* serial cohort after its first
success. A successful review is not an approval, a launcher input, a current
capacity assertion, or an instruction to retry. Neither the live coordinator
nor any workflow imports it.

- Pin the repository and head repository, exact run, attempt, head, branch,
  workflow bytes and image in the private review scope. The finite ordered
  cohort, expected canary runner, preceding baseline job, separately deferred
  job, host guard and historical spent-marker hashes also come from that scope,
  never from the observations being reviewed.
- Privately gather the complete exact attempt inventory and fresh host
  observations. Only an unassigned queued suffix after a contiguous successful
  prefix is allowed. A deferred job stays excluded even when the cohort clears.
- For every successful cohort job, independently match its assigned runner to
  the destroyed ledger resource, terminal result, verified cleanup steps and
  root-sealed serial checksum. The caller independently verifies provenance and
  idle host/custody before supplying data. The review function has no external
  access and cannot establish either on its own.
- Stop on a missing or changed receipt, mismatched scope, active assignment,
  unsettled custody, failure, cancellation or timeout. Preserve all spent
  records. No result from this contract activates or extends an epoch; any
  successor still needs its own reviewed authority and action-time guards.

Local synthetic contract check, in normal and optimized Python:

```sh
python3 -B -m unittest tests.test_core_post_canary_review
python3 -O -B -m unittest tests.test_core_post_canary_review
```

The fixtures are wholly synthetic. They do not establish live continuation,
capacity, runner assignment, teardown, or recovery for any specific host.
