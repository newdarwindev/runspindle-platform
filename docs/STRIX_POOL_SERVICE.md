# Strix runner capacity

The foreground service described in [serial validation](STRIX_SERIAL_SERVICE.md)
also supports an explicitly selected pool release. A source checkout cannot
activate slots. The operator must qualify all 13 Core jobs in serial order,
including the final Actions check, protect the ledger receipt and approve a
new signed release under exclusive custody.

## Handoff

Drain the existing coordinator. Verify the absence of live registrations,
guests, cgroups, payloads and unresolved reservations. Compare each physical
owner with the latest corresponding ledger events and independent stop
evidence. Missing historical generations require a fresh authorized decision.
Preserve the exact prior selector, source, user unit, network unit, writer
closure and restore evidence. Never rewrite earlier receipts or shared images.

Version 3 binds the serial qualification digest, the core image and manifest,
the original generation receipts, both source measurements, the independent
verifiers, the host helper, network inputs and explicit capacity policy. The
worker and the transaction independently verify the transition under the
original custody lock. The native schema, transaction, image reference and
archive disposal rules still apply. The pool has its own bounded reservation
method for an explicit slot. Mixed legacy enablement flags remain off.

Use `--staged-inspect` to compare the inactive release with live Core
results and the original reservation and teardown evidence. Apply the
network through the existing system network unit with all CI guests stopped. Its
`pool_network.py` entry point takes exclusive custody and refuses an occupied
slot. The dispatcher only verifies that topology. The selected `--check`
requires all the dedicated interfaces, service accounts, proxies and canaries.
Keep the original service startup checks, build mount and restart policy.
No network or image change is allowed from a worker.

## Coexisting desktop guests

Only a selected continuous release can carry a signed `host_guests` inventory.
The runtime observer double-checks each separate desktop VM against the exact
unit, user and group IDs, cgroup membership, service invocation, QEMU binary,
argument digest and both media identities. A missing or changed binding for
a running guest prevents admission. Host runner processes remain prohibited.
The runtime observation cannot issue a start, stop or writer receipt.
Image maintenance and general release changes still require every guest to be down.

The network service may restore its four dedicated TAPs while verified
desktop guests are running. It repeats the signed runtime checks before
and after setup. The boot, slot owners, desktop PIDs, service invocations
and process and cgroup identities must remain stable. Every CI slot must
be empty and released in the ledger. A guest outside the signed inventory,
an unknown TAP owner, a leftover disk or a live listener still blocks startup.
Releases without a desktop inventory require an empty host.

For a network-only repair with desktops online, bind the signed
`network_predecessor` to the current release digest and its rollback
record. The inactive release's `--staged-inspect` uses an independent
read-only observer. It verifies both signatures, the measured network and
inspection code, unchanged routes, physical owners, guest media, commands,
capacity policy, host helper and image. A reviewed desktop unit revision
requires a new exact digest. Ordinary staging keeps the empty-host check.
Verify all desktops again after network setup and use `--check` before
starting the dispatcher.

The Core sizing upgrade has a separate `sizing_predecessor` check. Drain
all workers, verify the last assignments and their disposal, then stage
the signed version 3 policy against the selected version 2 release. The
read-only observer checks both signatures and the rollback digest. It
requires identical desktop units, network, routes, image, qualification
receipts, host reserve and fleet cap. Only the Core profile, its boot and
verification code and the staging checks may change. Compare all desktop
and slot identities again before selection. Keep the previous sealed
release and both service pins for rollback.

If a shutdown interrupted an assignment, first reconcile its actual
GitHub conclusion, registration absence, original claim, host boot,
PID 1 invocation and stop event. Verify disposal, archive custody and
image release before reusing the slot. An absent process by itself does
not establish a clean stop. Preserve failed job results.

With this policy, queue discovery needs room for the smallest approved
guest plus the host reserve. A worker still has to fit its own profile and
all peers under the admission lock. Other applications and desktop guests
consume host memory and never count as fleet credit. The read-only
`strix-ci-slots --json` view is suitable for the continuous Conky panel.
It distinguishes live cgroups from recent matching Actions assignments.

Run `PYTHONPATH=.:tools python3 -B -m unittest discover -s tests -p 'test_strix*.py'`
for the host inventory, network handoff, startup and admission checks.

## Load trials

1. Start with two independent eligible Tether jobs after the exact Core proof.
   The Tether aggregate still depends on both results. Only the signed Tether
   head is eligible until its required check and teardown are complete.
2. Prefer eligible jobs that fit the next trial within the same dependency and
   auto-merge tier. Preserve the oldest ready job when a group must shrink.
   Auxiliary routes remain single guest. Each reservation has a distinct
   generation, resource, slot, runner name, job identity and dedicated label.
3. Serialize reservation through observed startup. Account for the other
   guests by their actual PID, service invocation and owner. Serialize runner
   registration per repository. Each listener rechecks its own job and
   current PR after the bounded wait for peers. A failed peer cannot authorize
   a dependent job or qualify a trial.
4. Compare the Actions execution intervals and independently observed VM
   lifetimes. Require positive simultaneous overlap, successful results,
   distinct assignments, measured peaks below limits, verified archive
   custody, registration removal, empty slots and released references.
   Commit a receipt for that release and width in the native control table.
   Increase the limit one slot at a time, up to four. No qualification is
   inferred from capacity, boot, queue size or a green unrelated check.

Size by the exact repository, workflow blob and job. Unrecognized profiles
use the full 7 GiB allowance. Only jobs sized at 3 GiB or less may use slot 3. Charge
all planned memory limits, crediting only resident anonymous bytes already
accounted for in available RAM. The fleet limit is 21 GiB and the host reserve
is 2 GiB. Defer on memory or I/O pressure. Budget every full overlay plus
overhead, a shared 24 GiB disk reserve and the 30 GiB root floor. Check the
mounted filesystem and underlying thin pool separately at each reservation.

The signed continuous policy version 3 uses the following measured
profiles. The host helper repeats the workflow and job lookup before
starting the guest. A match on the job name alone cannot reduce a limit.

| Profile | Guest MiB | Cgroup MiB | vCPUs | Eligible workload |
| --- | ---: | ---: | ---: | --- |
| compact | 1,408 | 1,600 | 2 | Measured slim aggregates and specific Console, Refinery and Platform mutations |
| small | 1,664 | 1,856 | 2 | Other measured slim validations |
| build | 3,328 | 3,584 | 4 | Exact measured medium Host, Platform and Tether partitions |
| core-build | 2,048 | 2,240 | 2 | Core `auth_1` through `auth_5` and `mutation_1` through `mutation_4` |
| core-rust | 2,688 | 2,944 | 4 | Core `rust` |

Only workflow revisions `744358f5cf2653f7bb39d38323b9331271967e7d`
and `df2d28230a3388c4b7e8e007f080551bfbfcd9cb` qualify for the Core
build profiles. The old 6,400 MiB allocation excluded slot 3 and required
14,848 MiB to admit even two builds. Four auth or mutation jobs now need
11,008 MiB including the full 2,048 MiB host reserve. Substituting a Rust
job adds 704 MiB and 2 GiB of overlay space per substitution. For example,
two Rust and two mutation jobs need 12,416 MiB of memory and 128 GiB free
on both the fleet filesystem and the thin pool.

Both profiles use a 2,048 MiB root-only swap file inside the disposable
overlay. Rust gets a 26 GiB overlay to retain space for test and Clippy
build outputs. The other Core partitions keep their 24 GiB overlays.
Boot checks require an empty swap inventory and at least 8,704 MiB left
after allocation for Rust, or 4,400 MiB for auth and mutation. Before
registration the worker verifies the exact active
file and usable size inside the isolated VM. Disposal removes the overlay.
The sealed image and host swap configuration stay unchanged.

For sizing changes, first exercise the pinned partitions concurrently
in isolated guests with the same limits and space for the runner. Check
timeouts, peak paging, free disk and host pressure. Verify the selected
release against real GitHub job and runner IDs, overlapping execution,
disposal records and independent refill on each slot.

Keep all legacy and auxiliary limits unchanged. Two
compact and two small guests require 8,960 MiB including the host reserve.
Four small guests require 9,472 MiB. Enforce and read back the actual
limits at boot. The helper test compares the entire launch command for
each pair of profiles, including isolation flags. Any proposed increase
in parallelism still needs overlapping Actions intervals and teardown proof.

## Reusing released slots

Once the original two, three and four job trials succeed, a successor can
bind their release digest and the digest of all three reports in the signed
pool policy. Verify every report against its original job assignments,
cgroup peaks, physical receipts and disposal records before enabling refill.
The independent capacity verifier repeats this comparison at admission.
Missing or changed evidence blocks the transition.

Keep a group to one repository and workflow blob, at most four comparable
PRs and at most sixteen already independent jobs. Each additional PR must
target the same protected base, have auto-merge disabled, and pass the usual
publication and source checks. Select it through its own exact ref and
durable intent. Keep main, existing source refs and PRs with auto-merge
enabled separate. All source checks run again in the worker and before
listener startup. A later aggregate or a dependent partition requires a
fresh group and verified prior results.

When a worker exits, match its job, runner, wave, sealed stop and release
record before reusing that slot. Continue to charge the other active and
starting guests. Recheck all physical owners and available resources inside
the locked reservation. A failed preflight can be deferred only if neither
of its two claim keys, a reservation, nor a live resource exists for it.
It contributes no result. A failed assigned job retains its actual GitHub
conclusion. Stop admitting during a drain and wait for every worker.

When pressure rises while a worker waits for the manager, release the
manager lock before waiting up to 40 seconds for pressure to subside.
Recheck budgets and authorization inside the reservation. If a worker
exits before reserving after a transient capacity or transport error, the
coordinator may return that one job to the end of the current group once.
Check both claim keys, the ledger and the slot before doing so. A new
worker performs the complete preflight. A second deferral goes back to
the normal queue. Never replay an assigned job, uncertain claim or PR
publication. Record the exception class without response data.

Before starting a worker for an auxiliary route, compare the current ref
with the exact event commit. A delayed workflow on a superseded main must
leave the other routes available. The worker repeats the source comparison.

If a GitHub status page lists fewer runs than it advertises, invalidate
that page and recheck it during the next inventory. Scan healthy statuses
independently. Recheck older active runs that no longer appear in the
recent results. Every hint still needs fresh proof before dispatch.

## Continuous use of four slots

The separately signed `continuous` policy requires all three original
capacity proofs. It extends refill across independent ordinary attempts.
It accepts four simultaneous slots and up to six open runs. Keep each run
in its own repository, at its exact head and workflow revision. Schedule
the component tier before composition. Preserve separate handling for
auto-merge requests, original CI refs and auxiliary images.

The single foreground coordinator writes one plan digest per physical
slot. Forked workers compare that shared record with their selected
release and their own exact job. They reconstruct each peer's plan
from the ledger, check both durable claim keys, and match the live VM
with its independent start record. Every admission repeats capacity
checks. Price all starting workers and use the largest disk allowance
present. When another large job would leave fewer slots available, use
compatible smaller jobs to fill the pool. At startup, look ahead across
up to five more queued runs for at most 12 seconds between reads within
the same tier. This step cannot publish new heads. Maximize the number
of jobs that fit and use FIFO to break ties on an empty pool. After six
bypasses give the first job priority and allow the pool to drain for it
when it could run alone. Repeat all capacity checks before reservation.

While guests run, collect new work through the same exclusive coordinator.
Verify the entire active set before committing a publication intent.
Only the non-merging tier can publish during a stream. Verify the exact
ref and permissions again and poll the read-only publication path during
GitHub indexing. Never reuse a slot on worker exit alone. Verify the
assignment and physical teardown, clear that one plan digest and admit
another job without waiting for unrelated slots. Check all predecessors
of an attempt before admitting its dependent jobs. Other registered
runners must match a different controlled attempt. Preserve failures.

If an auxiliary run is waiting, stop adding new ordinary runs after
30 minutes and drain the current attempts. All guests must finish on
shutdown. Unknown custody blocks reuse. The next coordinator starts from
the durable claims and fresh GitHub inventory.

In a qualified continuous pool, alternate between queued shared validation
and auxiliary work after each verified dispatch when both have eligible runs.
Keep an independent round-robin position for each class and FIFO order
within each workflow. A stale hint or hold does not consume a turn. If one
class has no eligible run, continue with the other. This affects queue
selection only. Existing PR publication and follow-up checks take priority.
Auxiliary waves still run alone, and validation still respects tier,
capacity and teardown checks. Restarting resets the in-memory rotation.

The `occupancy` event counts workers including startup. Measure running
guests separately using the four VM service cgroups. Use distinct
GitHub runner IDs and overlapping job intervals for actual Actions
concurrency. These three counts differ during boot and teardown.

### View the four slots

Run `python3 -IB tools/strix_slots.py` for one local snapshot. Use
`watch -n 2 python3 -IB tools/strix_slots.py` during a trial, or pass
`--json --seconds 600` for a ten-minute observation window. The command
reads only the selected service, filtered journal events, the read-only
SQLite ledger and system cgroups. It sends no GitHub requests.

The slot table includes the most recent GitHub observation and its age,
plus guest cgroup usage, peak and limit in MiB. The running count requires
a live VM, a registered slot and a matching job and runner observed within
30 seconds. The history starts at the later of service startup and the
window boundary. It uses host boot times for VM intervals and GitHub
timestamps for Actions. An active job contributes only through the last
matching observation. A job awaiting a final record can leave a temporary
gap. Read the last column of each time distribution for seconds at four
lanes. The displayed inventory is the last change announced by this
invocation. Candidate PRs and live runs can overlap. Neither count implies
an authorized job is ready. Keep actual qualification tied to the complete
assignment, teardown and check evidence.

## Keeping the four slots supplied

Verify the full ordinary image digest once at the start of each continuous
group under the shared publisher lock. Hold the lock through the last worker
and its cleanup. Each child still holds its own custody lock, checks the
production receipt against the current path and inode, and performs both
transition checks and the guest readback. A replacement image requires a
new verification. A concurrent stop can invalidate the physical peer
snapshot. Roll back that reservation and allow a fresh preflight only if
the job and slot remained unclaimed.

When many large builds are waiting, look for jobs from other eligible
repositories that fit the small slot. Give ready final checks priority.
An independent worker may start read-only checks while a peer is cleaning.
Before reserving, wait for physical cleanup and the repository registration
lock with the manager lock released. Repeat the checks after each wait.
Independent GETs can overlap within a single admission check. A later
check always opens a new group of reads.

Use the response headers on the actual GitHub requests to track all observed
REST reset times. The general quota endpoint can report a different reset
window. Forked workers share the lowest remaining count for each window.
Check the cleanup reserve before another admission. Honor a rate limit
across the whole pool, including a longer server-requested delay. Watch
`quota_window`, `quota_reserve` and `quota_pause` for changes.
An in-memory GET response can be reused only after GitHub returns 304
for the same path and entity tag. Discard cached bodies at fork. Keep
mutations and runner enrollment data out of this cache.

## Recovery and evidence

Select a single Platform follow-up blob per inventory. Keep the old
inventory and the matching previous signed release for rollback.
The inventory named `direct-routes-platform-node24-20261215.json`
differs from `direct-routes-statusline-20261205.json` only at workflow
417167694, where the reviewed checkout update changed the blob from
`2527359d13479c2ac1577067abe33b3e299c2e46` to
`7707cba3a39649055ba1782df772b05a650dcf81`. Verify that the main
workflow bytes differ only by the pinned checkout commit, that the
scaffold digest agrees, and that the route still requires a main
`workflow_run` with the dedicated scaffold label and original auxiliary
image. Sign the complete inventory digest. An additional blob on this
route is always invalid.

Read `inventory`, `queue_change`, `pr_changed`, `wave`, `group`, `pickup`,
`pressure_wait`, `preflight_held`, `preflight_retry`, `deferred`, `released`
and `trial_passed` events with their run and job IDs. Reconcile terminal jobs
against live GitHub Actions, the durable control entries, sealed VM receipts
and the archive verifier. Rejected or deferred work must leave other eligible
work discoverable. A lost registration cleanup response requires an exact
matching terminal assignment and proven guest disposal for an executed
job. Uncertain physical state stays occupied.

For a transient GitHub outage before listener startup, verify the unassigned
job, both claim keys, complete phase history, original start and stop,
sealed payload and released image reference. An offline registration left
by a failed configuration readback must be idle and match the exact name,
custom label and ID before removal. Recheck absence and job state after
removal. Preserve the original report. A fresh claim adds a suffix for
each interrupted resource, with at most two such predecessors. Crossing
a release boundary requires the signed record of each interruption.
Reject a prior runner assignment, job execution or failed check. A recovery
receipt never qualifies a job.

For a reservation that never transferred the slot to QEMU, keep the last
physical owner and the failed report intact. Verify that the same owner
and host boot persisted from the signed release through independent
observations before and after disposal of the two unused staging files.
Check the entire event sequence, absence of VM receipts and enrollment,
both original indexes, the released image reference and the unassigned
job on GitHub. A subsequent signed release may name this exact reservation,
its complete details digest and both immutable observation digests in
`prelaunch`. It grants no credit for execution. A new claim still needs
the normal live authorization, resource checks and unique index suffix.
No other reservation inherits that decision.

Run `tests/test_strix_pool_prelaunch.py` to exercise host launch and stop
by script pathname with simulated inputs for all four slots and negative
cases for unauthorized release decisions, changed owners and conflicting
evidence. The host entry runs in isolated mode without a parent package.

For rollback, drain again and reverify all owners under exclusive custody.
Restore the verified previous network and selector only when their owner
decisions still apply. If the trial changed an owner the prior release held,
issue a fresh signed reconciliation for the rollback source. Keep the newer
records, previous activations and all protected logs intact.

Run `tests/test_strix_pool.py`, `tests/test_strix_pool_claims.py`
and `tests/test_strix_pool_refill.py`
alongside the serial, queue, routing and image binding tests. A successful
test suite alone cannot promote a slot.
