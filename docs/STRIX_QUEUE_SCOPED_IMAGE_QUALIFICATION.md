# Queue-scoped Strix candidate qualification

Status: design for review with read-only plan inspection and a bounded candidate
observation wrapper. Image acceptance and activation are not claimed.
`runner_fleet.candidate` and its existing acknowledgment plan authorize only
bounded repository queue observation. A passing observation receipt explicitly
leaves `rollout_qualification: not_claimed`.

The read-only inspection command is:

```sh
PYTHONPATH=tools python3 -m runner_fleet.queue_qualification --plan /absolute/private/qualification-plan.json
```

It exits 2 even when the plan and bytes match. Running it on the existing
queue-observation plan exits blocked before digest reads.

The independent read-only source check is:

```sh
PYTHONPATH=tools python3 -m runner_fleet.queue_workflow_preflight --plan /absolute/private/qualification-plan.json
```

It compares each pinned SHA with the current remote ref, then reads the exact
workflow source from GitHub. It requires a static isolated Strix lane, pinned
credential-free checkout and implemented-validation step, plus the platform
`ci/*` push workflow. This check does not run validation commands or qualify
the image. The last recorded source-preflight result is stale. Tether's
candidate workflow reached protected `main` when [PR #88](https://github.com/newdarwindev/runspindle-tether/pull/88)
merged. The standalone `validation / strix-linux-x64` check succeeded for
PR-head `c89193458c6882570510b21d5dbf2ecb5be5a7e8` in [run 49590634871](https://github.com/newdarwindev/runspindle-tether/actions/runs/49590634871)
and merge commit `dd3e56fba287e70a604e1792182fc194b98794f9` in
[run 49592740126](https://github.com/newdarwindev/runspindle-tether/actions/runs/49592740126).
These runs verify the standalone source/image-binding check; they do not
establish that the private plan pins the current source, fill the queue
candidate workload cell, or prove candidate capacity and lifecycle. Re-run the
read-only preflight against the exact private plan before any campaign. The
owner-approved foreground Tether admission remains subject to the separately
reviewed absent-marker service guard, whose current state is not established
here. The other three supporting workflows reached reviewed `main` revisions
on December 7.

After reviewing the exact private plan and its repository-wide assignment
warning, the bounded observation wrapper is invoked with both acknowledgments:

```sh
PYTHONPATH=tools python3 -m runner_fleet.queue_qualification \
  --plan /absolute/private/qualification-plan.json --execute \
  --acknowledge-repository-queue --acknowledge-qualification-scope
```

It requires the exact remote-source preflight to pass before runner registration,
then reuses `runner_fleet.candidate` for admission, guest execution and cleanup,
then checks the exact image and protected pairs again. It retains the raw
candidate-queue receipt and always exits 2 with qualification blocked, even if
that raw observation passed. Its live fault trials remain separate from
admission under this command; this command is not an image promotion procedure.

The read-only workload ledger takes a private selection of exact campaign and
resource IDs:

```sh
PYTHONPATH=tools python3 -m runner_fleet.queue_acceptance \
  --plan /absolute/private/qualification-plan.json \
  --selection /absolute/private/workload-selection.json
```

The selection binds `schema_version: 11`, the canonical `plan_id`, exact
`image_sha256`, and distinct `workloads` and `faults` lists of
`{scenario, campaign_id, resource_id}` records. The capacity/fairness fault
uses `{scenario, campaign_id, resource_ids: [first, second, third],
selection_event_id}`. The freshness/isolation fault uses
`{scenario, campaign_id, resource_ids: [first, second]}`. The architecture
exclusion fault pins one positive resource, its decision event, and the
negative repository, run, attempt and job IDs. The ledger rechecks each
selected run attempt, job and retained log against GitHub. Missing,
duplicate or reused evidence blocks the corresponding cell. Registration
cleanup can become eligible only when a separate live job also passes
independent SQLite, host slot and GitHub runner-removal readback. The
`cancellation` cell accepts only a distinct cancelled live GitHub job in an
otherwise clean, blocked candidate campaign. Its read-only verifier checks
the exact planned source and run attempt, durable `job cancelled` failure,
and runner and guest teardown. A passing cancellation cell does not turn the
campaign or candidate image green. The `guest-loss` cell requires a distinct
job claimed by the candidate before the guest stopped unexpectedly. Its
read-only verifier checks the pre-cleanup
inactive guest observation, exact run identity check, failed remote job outcome,
and independent teardown. It never requests remote run cancellation. The
capacity/fairness cell additionally requires three distinct live jobs,
two-slot overlap, and durable policy and reservation readback. The
freshness/isolation cell also requires two live
guests, raw boot probes and a simultaneous peer challenge. Architecture
exclusion requires an incompatible ARM64 job observed beside a selected Strix
job, with no candidate reservation or runner claim. The manager restart during
work fault pins the original and recovery process logs by absolute path,
SHA-256 and size under one pre-created private
`candidate-process-logs/trial-<32-hex>/` directory as `before.log` and
`after.log`. Its read-only verifier requires distinct process markers, one
durable recovery event between an in-progress claim and cleanup, the same
GitHub job spanning that event, a durable per-campaign checkpoint settlement,
and independent teardown.
Preserve both logs. Cleanup restart uses the same pinned log shape and requires
the completed job, guest destruction before process loss, runner removal after
recovery, a unique settled checkpoint, and independent teardown. Drain/resume
uses a candidate-only pause row and a reservation guard in the same SQLite
writer transaction. Its read-only verifier requires a durable pause while one
job is active, a fresh queued observation with no active guest, no reservation
before resume, and a second distinct job admitted after resume. Deliberate
failure/fix requires two separately settled campaigns and a pretrial arm event
that binds the reviewed failing and fixing source revisions. Its read-only
verifier checks the named failing and passing steps, marker-bearing logs,
one-file fix patch and complete cleanup. Its opt-in one-reservation candidate
cap limits each fault campaign to one runner while retaining repository-wide
assignment checks. No live trial has been run. The current
execution gaps and required trial evidence are in
[STRIX_REMAINING_FAULT_TRIALS.md](STRIX_REMAINING_FAULT_TRIALS.md).
The command always exits 2 and never qualifies or promotes the image. Run the
image/rollback inspector separately before treating its workload result as
current evidence.

The final read-only gate accepts the same plan and selection paths:

```sh
PYTHONPATH=tools python3 -m runner_fleet.queue_final_review \
  --plan /absolute/private/qualification-plan.json \
  --selection /absolute/private/workload-selection.json
```

It reports eligibility for owner review only after every live cell and idle
host check passes. It holds the existing fleet and direct admission locks
through the complete readback and blocks if either lock is unavailable. It
never qualifies or promotes the image.

For an interrupted candidate campaign, the read-only recovery preflight is:

```sh
PYTHONPATH=tools python3 -m runner_fleet.queue_recovery_preflight \
  --plan /absolute/private/qualification-plan.json
```

It requires the exact active checkpoint, source and image pins, live job claim,
guest ownership and runner inventory while holding both admission locks. It
reports eligibility for recovery review only. The separate existing-work
resume command requires explicit owner review and acknowledgment before a live
trial:

```sh
PYTHONPATH=tools python3 -m runner_fleet.queue_campaign_resume \
  --plan /absolute/private/qualification-plan.json --execute \
  --acknowledge-existing-runner-recovery
```

It cannot reserve a new runner, retains a recovery event and unique receipt,
and leaves the candidate unqualified. It has synthetic coverage only; it has
not been run on an interrupted live campaign. Cleanup restart has a separate
read-only preflight, existing-effect-only recovery command, and read-only
fault reviewer. Those paths also have only synthetic coverage; no live
cleanup recovery has been admitted.

For a retained resource, `runner_fleet.queue_cleanup_review --campaign PATH
--resource-id ID` independently reopens fleet SQLite read-only and checks the
destroyed reservation and teardown events, observes the host slot, and pages
the live GitHub runner inventory for both runner ID and name. It reports only
eligible cleanup evidence. This snapshot alone does not fill the
registration-cleanup fault cell; `queue_registration_review.py` also binds an
attributed, distinct live job and its exact GitHub log before the ledger can
mark that cell eligible. It cannot qualify an image.

## Assignment and approval

An ephemeral runner registered in one of the eleven configured repositories can
claim any matching trusted `main` or `ci/*` push or manual job in that repository.
This procedure accepts that repository-wide assignment scope. Post-assignment
classification cannot prevent an untrusted job from starting. The operator must
review a separate purpose-bound qualification plan before any guest registration.
The observation plan and its acknowledgment cannot authorize qualification.
Before execution, show the existing campaign's all-caps repository-assignment
warning. The owner approved repository-wide assignment on December 7. A
reviewed executable plan and its explicit execution acknowledgment remain
prerequisites to live qualification effects.

The new plan must bind the exact image path/digest, image source, controller,
recipe and tool closure digests, the source-named candidate manifest digest,
execution source/controller digests, all eleven repositories in configuration
order, each repository's reviewed workload ref, workflow path and exact source SHA, bounded
admission and cleanup, the complete acceptance matrix, and
qualified/rollback pair digests. A changed input or scope
invalidates approval. The plan must never claim exact-run isolation.

## Required procedure and gates

1. Complete the distinct qualification acceptance command. The schema validator
   in `tools/runner_fleet/queue_qualification.py` rejects an observation plan,
   requires ordered scenario and rollback pins, and checks actual candidate,
   executor and protected-pair digests. Its opt-in execution path collects
   bounded queue observations only.
   Keep the candidate observation command and receipt semantics unchanged. Refuse a
   reused observation plan, ambiguous claim, dirty executor, active manager,
   occupied or uncertain capacity, or undrained state. Hold the fleet lock.
2. Before and after each campaign, verify sealed image bytes and bindings from
   the source-named immutable manifest. The shared `candidate.json` pointer may
   advance to another image and cannot serve as this candidate's authority.
   Verify installed tools and unchanged qualified/rollback pairs. Use the bounded
   two-slot lifecycle. Record actual GitHub run, attempt, job, workflow, source
   SHA, labels and runner ID after assignment. A different trusted job may run
   but cannot satisfy an unrelated acceptance cell. Stop admission after an
   untrusted or unattributed claim and verify guest and runner cleanup.
3. Use a private acceptance ledger keyed by exact image digest and scenario.
   Each passing cell needs a distinct attributed live result, asserted test
   execution, full job log, isolation/freshness evidence, peak use, guest stop,
   runner deregistration and released reservation. Reject duplicate, stale,
   missing or mismatched evidence. Timeouts and uncertain cleanup block.
   Multiple bounded campaigns may contribute cells. The ledger must preserve
   each campaign's cleanup and image identity independently; it cannot turn
   one two-job observation into eleven-repository or fault-matrix coverage.
   `tools/runner_fleet/queue_workload_review.py` provides a read-only
   workload evidence check: it compares the exact attempt's GitHub run/job,
   registered runner, labels, exact queue creation and job time interval,
   implemented-validation step and remote job log
   with the retained private receipt and planned ref/SHA. Its result is eligible
   workload evidence, never an accepted matrix cell. The read-only
   `queue_acceptance.py` ledger aggregates these checks for the platform push
   and eleven repository workloads, independently rechecks each workload's
   released reservation, stopped guest and removed GitHub runner, rejects
   duplicate resource/job identities, and keeps every unselected fault cell
   blocked. All ten fault cells have independent read-only verifiers; all live
   trial evidence remains to be collected.
   `queue_capacity_review.py` can independently confirm that two distinct
   attributed jobs occupied both guest slots at the same time: it compares
   GitHub job intervals, durable running and cleanup events, and each guest's
   independent teardown. Its result is capacity overlap evidence only. The
   `two-slot-capacity-fairness` fault cell stays blocked until live queue order
   and scheduler choice prove fairness as well. Candidate scheduling now retains
   a compact `candidate_selection` event when at least two repositories compete;
   it records the observed queue, exact source and lane routing fields, cursor,
   and policy proposal before memory and reservation checks. It retains at most
   100 queued identities and skips unchanged snapshots. A proposal is not
   evidence of admission or fairness by itself; the later reviewer must match
   it to actual reservations and jobs.
   `queue_fairness_review.py` performs that read-only comparison for a
   three-repository trial: two attributed jobs must overlap in different slots,
   and the third queued job must receive a reservation after one slot's durable
   teardown. It replays the recorded policy choice and requires independent
   cleanup for all three jobs. Its result is eligible fairness evidence only;
   the acceptance ledger can mark this fault cell eligible after the distinct
   live trial is selected and reviewed. The overall image verdict stays blocked.
   The candidate campaign also attempts an optional live peer challenge when
   both owned guests are running. Host SSH reachability to each guest precedes
   denial probes from each guest to the other guest's SSH port. A failed or
   missed challenge does not change the bounded observation verdict.
   `queue_isolation_review.py` compares both retained challenges with durable
   events and the raw boot-time isolation probes, including fresh workdirs,
   then requires the two-slot job and cleanup readback. Its result is eligible
   isolation evidence only; the ledger can mark the freshness/isolation cell
   eligible after a distinct live trial is selected and reviewed.
   `queue_architecture_review.py` checks a two-repository decision containing
   one planned Strix job and one planned ARM64 Mac job. It reads the exact
   GitHub negative-control job, replays the Strix choice, verifies the positive
   reservation and cleanup, and rejects any candidate reservation or runner
   claim for the Mac job. The ledger can mark that cell eligible from a
   separately selected live trial; it does not qualify the image.
   `queue_final_review.py` is the read-only gate after every cell has live
   evidence. It repeats the exact image, rollback and remote-source inspections,
   requires the complete eligible matrix, checks durable drain and reservation
   state, both stopped guest slots, inactive controllers, and no fleet or direct
   runner registrations in the configured repositories. Its possible success
   result is eligibility for a separate owner image review, never image
   qualification or promotion. With the remaining fault cells blocked, it
   returns blocked.
   Technical Explainer Video and Tether retain their existing run-specific direct
   workflows; their separate manual `candidate-fleet-qualification.yml` workflows
   are the planned queue-scoped workloads. Tether's workflow must reach a
   reviewed `main` revision before its acceptance cell can run. Langfuse
   Monitor's manual qualification workflow, Homelike KPI Conky's validation
   step, and the Video candidate workflow are now on `main`.
   Candidate scheduling admits the Video candidate workflow only after GitHub
   reports the exact owner, `main` branch, manual event, Strix labels and job
   name. The normal fleet still admits only its original Video workflow path.
4. Qualify a platform `ci/*` push at its exact SHA, then all eleven repositories
   on the same image. Prove deliberate failure/fix, two-slot capacity and
   fairness, freshness, registration cleanup, cancellation, guest loss, manager
   restart during work and cleanup, drain/resume, and incompatible architecture
   exclusion. Green CI never substitutes for a fault observation.
5. Independently review the exact image, source, executor and full matrix. Only
   then seal a private qualification verdict. Promotion to the qualified pair
   is a separate atomic, rollback-preserving operation. Never rewrite a shared
   hard-linked image. Re-run preflight against promoted bytes.

`tools/fleet.py image-status` checks identity but exits blocked. `tools/fleet.py
qualify` dispatches workload jobs using the installed qualified image and leaves
the fault matrix pending. Neither qualifies the available candidate by itself.

## Direct controller release

After promotion and preflight, independently confirm the repository queue hold
is released in its authoritative control source. An empty queue, candidate
receipt or Conky display does not prove release. Bind the direct controller to
reviewed clean source and qualified image, retain its build-volume mount check,
restart it, and verify the queued GitHub run/attempt/job and source SHA are
actually claimed by its ephemeral runner. Fix remaining Conky errors after the
runner is healthy.

The present design has not identified an authoritative release record for the
queue hold. The implementation review must name and verify that record before
service restart; the fleet `drained` flag alone does not establish any separate
GitHub-side hold state.

Review must include negative tests for wrong image/executor/workflow, extra
repository, reused observation plan, duplicate or stale receipt, untrusted or
unattributed claim, missing scenario result, timed-out cleanup and changed
rollback bytes. Until implementation, live evidence and independent review pass,
the qualification verdict remains `blocked` and the controller stays drained.
