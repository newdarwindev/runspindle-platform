# Remaining Strix candidate fault trials

Status: design input for the queue-scoped a8 candidate. No trial or image
qualification is claimed. The private selection currently has no live receipts.
The ledger and final review gate keep both cells blocked.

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

Prepare an explicit failing source revision and a later fixed revision on a
reviewed `ci/*` or protected `main` ref, with the exact workflow path, diff,
expected failing step, and a unique nonsecret trial marker recorded before
admission. The current qualification plan pins only one revision per
repository, so it cannot identify both sides of this trial.

Run a bounded candidate campaign at each revision. Retain separate raw
receipts and complete GitHub run, attempt, job, and log evidence. A reviewer
must prove the first job failed at the intended step with the marker and
durable failed cleanup, the second job passed at the fixed SHA with independent
cleanup, and the fix revision descends from the failure revision with the
reviewed change. It must reject reruns, unrelated infrastructure failures,
missing logs, source drift, or reuse of either job in another acceptance cell.
No failing branch is pushed or job dispatched by this document.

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
guest destruction or admits work. Both have synthetic tests. An independent
live reviewer and an approved interruption trial are still required; these
paths alone do not fill the cell. The read-only
`runner_fleet.queue_restart_cleanup_review` verifier now requires the two
private process logs, a passing exact job completed before cleanup, guest
destruction before the recovery event, runner removal after it, and a closed
checkpoint. A live interruption trial has not been admitted.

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
To test drain/resume without changing the qualified fleet, add a separate,
explicitly authorized candidate control path. It must record a durable drain
request, stop new reservations while allowing owned work to finish, verify
both slots and registrations, then resume bounded candidate admissions under
the same exact source and image pins. The reviewer must compare queue and
reservation events before drain, during drain, and after resume, including a
queued job that was not claimed while drained. Restoring the standing fleet is
a distinct later operation and cannot substitute for this candidate cell.

## Admission order

Finish and test the resumable campaign and fault reviewers before proposing
these live trials for owner admission. Freeze the exact executor revision and
private plan before the first live receipt: a later source change invalidates
the receipt's execution binding. Re-run image, rollback, source, capacity,
controller, guest, SQLite, and runner preflights immediately before each
separately approved trial. Preserve all non-disposable logs and stop on an
uncertain effect. The final read-only gate remains an owner-review eligibility
check; image qualification and promotion require separate decisions.
