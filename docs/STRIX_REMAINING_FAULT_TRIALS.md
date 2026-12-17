# Remaining Strix candidate fault trials

Status: design input for the queue-scoped a8 candidate. No trial or image
qualification is claimed. The private selection currently has no live receipts.
The ledger and final review gate keep every cell without live evidence blocked.

## Current execution boundary

`runner_fleet.candidate.run_campaign` creates a fresh random campaign ID, holds
`manager.lock`, keeps durable `drained` true, and records an active checkpoint
before admission. It writes its receipt after the bounded foreground loop and
cleanup finish. It marks the checkpoint `cleaning` before teardown and closes
it only if cleanup and readback are
clean. A fresh campaign rejects an active or recovery-needed checkpoint and
rejects a missing or changed closed receipt. `SIGTERM` asks the loop to stop
and clean up; a hard process loss can leave an active or uncertain reservation.
`runner_fleet.queue_campaign_resume` now has an existing-work-only entry point
for an active checkpoint with an attributed running job. It rechecks the
preflight under both locks, disables new reservations, advances only owned
work, and retains a recovery event and unique receipt. It has synthetic tests
but no live trial. The normal fleet service is stopped and drained
throughout the candidate campaign. Consequently, a restart of that service
would exercise a different controller and assignment boundary, and would not
prove candidate campaign recovery.

The read-only ledger must not infer any of the cells below from a passing job,
an inactive unit, a cleanup-only receipt, or a synthetic test. All selected
jobs must remain distinct from the 12 workload and other fault cells.

## Deliberate failure and fix

Prepare an explicit failing source revision and one later fixed revision on a
reviewed `ci/*` ref. Before either candidate admission, create a private
manifest with the repository, ref, workflow path, failure and fix commit SHAs,
unique `RUNSPINDLE_FAULT_...` marker, expected step name, sole changed file,
and SHA-256 of GitHub's compare patch text. The fixed commit must be known at
arming time, even if the trial ref still points to the failure commit. Review
the exact diff and source before arming. The qualification plan still pins the
normal repository workload revision; the separate arm event binds both fault
revisions without changing that workload's acceptance target.

`runner_fleet.queue_failure_fix_arm --plan PLAN --manifest MANIFEST` inspects
the candidate and source, checks the inactive controllers and fleet locks, and
reports eligibility without writing. Its `--execute
--acknowledge-failure-fix-trial` mode records the exact manifest and plan ID
as `candidate_failure_fix_armed` before either reservation. This is an
evidence-recording step only. A separate reviewed live trial admission must
cover its exact branch pushes, job triggers and bounded candidate campaigns.
Arming does not grant that admission itself.

Run a bounded candidate campaign on the failure revision and retain its
blocked-but-clean raw receipt and complete GitHub run, attempt, job and log.
Use `--single-reservation-trial --acknowledge-single-reservation-trial` for
each campaign. This stores a one-reservation limit in the candidate control
row and checks it in the same SQLite writer transaction as reservation, so a
later queued job cannot use the other slot in that campaign. It still cannot
choose which compatible repository job claims the single runner; inspect the
exact queue and stop if a different job is assigned.
After independent teardown, fast-forward the same trial ref to the fixed
revision and run a separate bounded campaign. Select the arm event and both
campaign/resource IDs in ledger schema 11. The read-only
`runner_fleet.queue_failure_fix_review` checks the pretrial arm event, exact
GitHub ref and one-commit, one-file compare patch, both workflow sources and
marker-bearing files, first-attempt runs, the named failing then passing step,
both remote and retained logs, ordered reservations, settled campaign
checkpoints and independent cleanup. Either job reused in another acceptance
cell blocks the ledger. The command has synthetic tests only. No failing
branch has been pushed or job dispatched for this trial.

## Manager restart during work

The startup checkpoint now records campaign ID, exact plan and executor digests,
image and protected-pair digests, admission deadline, and phase. Existing
resources retain their job deadlines. Complete the independent live recovery
review. The read-only
`runner_fleet.queue_recovery_preflight` checks an active checkpoint, current
image/executor/rollback pair, both admission locks, durable running resources,
live guest and runner ownership, and exact GitHub claims; it admits no work.
The existing-work resume command acquires the same manager lock, rejects a
changed source/image/rollback pair, reconstructs watched run attempts and
reservations, and continues or fails closed without registering a replacement
runner. A live trial still needs retained pre-restart and post-restart process
logs and independent review of its durable recovery event and exact job. The
read-only `runner_fleet.queue_restart_work_review` verifier checks those
bindings for one selected resource, including a per-campaign settled checkpoint
event and distinct process markers. This event keeps the receipt reviewable
after the current checkpoint advances to later campaigns. The verifier does
not supply the live trial or recover a guest.

The live trial must restart the campaign process while an attributed job is
running, observe the exact existing runner/job after recovery, then prove the
job outcome and guest/runner cleanup. A process stop that merely invokes
ordinary `finally` cleanup does not fill this cell. A hard loss that leaves
uncertain ownership also does not fill it until independent reconciliation
proves every effect.

Before any separately approved live trial, create a mode-0700
`candidate-process-logs/trial-<32-hex>/` directory in the private state
directory. Open `before.log` with mode 0600 before launching the bounded
qualification command, and retain its complete stdout and stderr. Once a
single attributed job is in progress, retain the exact job identity and stop
only that campaign process. Run the read-only recovery preflight before the
existing-work resume command; capture that separate process in `after.log`
under the same trial directory. Preserve both originals and record each
absolute path, SHA-256, and size in the selection. The acceptance ledger then
checks the markers, the durable recovery event, the exact job interval, and
cleanup. Missing or changed logs leave the cell blocked.

## Manager restart during cleanup

Candidate cleanup now retains ordered `candidate_guest_destroyed` and
`candidate_runner_removed` events. The first records the exact slot, runner
identity, inactive guest observation, and empty slot after guest teardown; the
second records runner absence after deregistration. Both are durable before
the resource can become destroyed. On restart, reconcile only campaign-owned resources;
retry an operation only after its prior effect is known. Preserve all logs and
raw state. The live trial must interrupt cleanup between two durable effects,
restart the same campaign, and prove one final destroyed reservation, stopped
guest, absent runner registration, and no duplicate or foreign teardown.

The current `cleanup_campaign` still runs only in the original process's
`finally` block. The read-only `runner_fleet.queue_cleanup_recovery_preflight`
requires one exact cleaning reservation, the ordered effects, an inactive
empty guest slot, the expected runner inventory, and the completed trusted
job. The separately acknowledged `runner_fleet.queue_cleanup_resume` command
can finish only that existing runner removal and reservation; it never replays
guest destruction or admits work. Both have synthetic tests. The read-only
`runner_fleet.queue_restart_cleanup_review` verifier requires the two
private process logs, a passing exact job completed before cleanup, guest
destruction before the recovery event, runner removal after it, and a closed
checkpoint. An approved live interruption trial and its retained evidence are
still required to fill this cell.

For that separately approved trial only, the bounded qualification command
accepts `--hold-after-guest-destroy-seconds 60` together with
`--acknowledge-cleanup-fault-interruption`. The hold starts only after a
successful job and a durable, independently observed guest-destroyed event.
It limits the campaign to one reservation and ends after at most 90 seconds;
if the process survives, cleanup continues and the campaign stops admitting.
The operator must observe the exact hold event, confirm that the runner
registration still exists, then stop only the original campaign process and
run the read-only cleanup recovery preflight before any recovery action.
Preserve complete before and after process logs in one private trial directory.
The hold flag is inactive in ordinary campaigns and grants no live admission.

## Drain and resume

The bounded candidate command intentionally never clears durable `drained`.
Its separate `candidate_drain_control` row starts unpaused for each campaign.
`runner_fleet.queue_drain_control` inspects the exact plan, remote workflows,
inactive standing controllers, live campaign process identity, and admission
deadline. Its default mode opens SQLite read-only. `--pause --execute` requires
`--acknowledge-candidate-drain-trial` and writes the paused control row and
`candidate_admission_paused` event in one transaction. Candidate reservations
check that row inside their own writer transaction, so a reservation cannot
commit after the pause event. Existing owned work may finish. `--resume` first
requires zero active resources, empty guest slots, absent fleet runner
registrations, and unchanged image, executor, rollback and remote source.
It writes `candidate_admission_resumed` only while the original process is
still alive and the bounded admission window remains open. Neither command
starts a runner or changes the normal fleet's durable drained flag.

The candidate manager records `candidate_paused_queue_observed` only when a
fresh poll begins and ends under the same pause transition and no resource is
active. The read-only `runner_fleet.queue_drain_review` verifier selects two
distinct resource receipts and the pause, queue and resume event IDs. It
rechecks both live GitHub jobs and independent cleanup, requires the first job
to span the pause and finish before the queue snapshot, proves the later job
was queued without a runner during pause, rejects any reservation or control
transition between pause and resume, and requires the later reservation after
resume. The selection ledger prevents either job from filling another cell.
The control command and reviewer have synthetic tests only; no live trial or
image qualification is claimed. Restoring the standing fleet is a distinct
later operation and cannot substitute for this candidate cell.

## Admission order

Finish and test the resumable campaign and fault reviewers before proposing
these live trials for owner admission. Freeze the exact executor revision and
private plan before the first live receipt: a later source change invalidates
the receipt's execution binding. Re-run image, rollback, source, capacity,
controller, guest, SQLite, and runner preflights immediately before each
separately approved trial. Preserve all non-disposable logs and stop on an
uncertain effect. The final read-only gate remains an owner-review eligibility
check; image qualification and promotion require separate decisions.
