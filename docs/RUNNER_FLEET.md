# Disposable runner fleet

Strix has a QEMU/KVM execution backend and a transactional manager. Live push,
cleanup, recovery and unattended qualification must pass before startup is
enabled or branch protections require `validation / strix-linux-x64`. Source
implementation and synthetic tests alone do not establish deployment evidence.
Both Mac lanes remain pending with their original memory reserves and gates.

The Mac ARM64 qualification workflow now names the two labels already present
in `fleet/config.json`. Manual dispatch chooses exactly one lane, defaulting
to Strix for the existing qualification collector. The partitioned validation
workflow retains its existing Strix route; Mac validation remains pending.
Admission requires the complete configured label set, including OS and
architecture. The [Mac ownership ledger](MAC_LEDGER.md) reserves a single
slot and reconciles owned guest identity, but boot is blocked. This workflow
definition and ledger do not provide a qualified Mac guest image, operational
manager or successful Actions execution. Do not dispatch them until the
Mac prerequisites below are qualified; no runner is presently registered by
the Mac preparation commands.

For the one shared Mac slot, the existing preflight requires 6 GiB host reserve
plus the larger 4 GiB Tart lane, or 10 GiB conservatively available. The 3 GiB
Lima lane would separately require 9 GiB. Preflight counts only free and
inactive pages on macOS; a memory-pressure percentage does not replace that
gate. Preserve the reserve and run one guest at a time. If the threshold is
unmet, close optional foreground workloads and remeasure or use a machine
with enough RAM. Do not reclaim memory by deleting user data or changing
global services. Keep raw host observations in private state, outside Git.

Mac activation additionally requires a digest-pinned ARM64 Linux image and
runner/toolchain closure, a separately pinned macOS Tart image and toolchain,
recorded notices, host-enforced guest egress denial with live host/LAN
canaries, a single-slot durable manager with restart reconciliation and
repository-scoped ephemeral registration, and real launchd-context credential
checks. The existing stopped Tart pilot and an interactive `gh` session do
not satisfy these gates. A Linux ARM64 DSPy test must use its locked Linux
Python/wheel closure inside a disposable Linux guest; macOS host packages
cannot be substituted. After code and independent negative tests, run the
24-cell qualification and operational fault matrix before any owner-operated
activation or requirement change.

## Execution boundary

Two fixed slots each reserve 4 vCPU and 6 GiB. Starting, cleaning and uncertain
resources occupy capacity. SQLite WAL transactions persist reservations before
external effects; an exclusive process lock prevents competing managers.
Dedicated unprivileged VM accounts run QEMU through bounded transient systemd
units. Guests receive an ephemeral SSH public key and a repository registration
token over SSH stdin. Account credentials remain in host-side `gh`.

`host_helper.py` is installed root-owned under `/opt/runspindle-fleet`. Its
accepted operations and slot paths are fixed. Fleet TAPs never bridge existing
networks. The fleet-owned nftables table is installed atomically before boot;
it denies host, LAN, peer and Internet traffic except each slot's own HTTPS
CONNECT proxy and replies to host administration. IPv6 is denied. No existing
firewall tables are flushed. `fleet/egress.json` records domain permissions.
The proxy resolves every connection, rejects any private/reserved/multicast
answer and dials a validated numeric address without another DNS lookup.

Live synthetic host and LAN canaries must first be reachable from the host,
then unreachable from the guest before runner registration. Pre-registration
probes also verify absent personal mounts, management keys, Docker sockets and
previous workspaces. Failures retain diagnostics and occupy capacity until
cleanup is established. No guest is a personal/persistent runner.

## Image preparation

`fleet/image-inputs.json` pins Ubuntu, runner, Rust and Node checksums and
licenses. A changed download fails verification. The guest package/license
manifest records package versions and copyright hashes. The image recipe pins
the current core and host validation commits, fetches their committed
`Cargo.lock` closures (including core's pinned host Git dependency), and runs
their actual test and Clippy commands with Cargo offline. The manifest records
checkout and lock hashes, registry archive checksums and crate license fields.
The build writes `candidate.qcow2` and `candidate.json` to the private state
directory. Promote those bytes to `qualified.qcow2` only after fresh-guest
workload, integrity, isolation and cleanup checks pass. No image binaries
belong in Git.

On Strix, after reviewing source and prerequisites:

```sh
sudo python3 tools/runner_fleet/bootstrap_host.py
python3 tools/runner_fleet/build_image.py
python3 tools/fleet.py preflight --host strix
python3 tools/fleet.py install --host strix
python3 tools/fleet.py status --host strix
python3 tools/fleet.py resume --host strix
```

The bootstrap installs only fleet accounts, root-owned code, TAPs, rules,
proxies and canaries. Image preparation shares the manager's capacity ledger.
The base image is sealed root-owned/read-only, and its digest is checked before
preflight and resume. Installation runs a fresh disposable guest probe, checks
resources and all repository permissions, and probes existing `gh` credentials
in the actual systemd User/DBus context. Missing background credentials block
installation; credentials are never replaced. The manager starts drained and
startup remains disabled. `resume` requires a recent successful preflight.

## Operation and reconciliation

[Build retention and stopped-slot recovery](RUNNER_BUILD_RECOVERY.md) describes
source fixes, preserved original/capture locations, and the separate approval
needed to reconcile an already uncertain build reservation.

The manager polls every 30 seconds, selecting explicitly labelled trusted
`main`/`ci/*` push/manual jobs round-robin across the eight repositories. Labels
cannot bind a runner to one queued job: the actual claimed job, SHA and runner
ID are persisted independently from the triggering queue reservation. Runners
register repository-scoped, ephemeral, with updates disabled against the pinned
image. Every runner executes at most one job.

Boot is bounded to 240 seconds, registration to 90 seconds, waiting for a claim
to 180 seconds, job execution to 900 seconds and guest lifetime to 1500 seconds.
Cleanup operations have bounded subprocess deadlines. Timeouts record failed
or blocked reasons. Diagnostics, GitHub logs and the ownership ledger remain
outside guests under the private state directory. Cleanup must confirm stopped
VMs, absent disks/seeds and absent runner registrations before releasing a slot.
A lost reply preserves uncertain ownership. On restart, interrupted boot or
cleanup is reconciled before replacements; live running guests can continue.
Direct Strix jobs discard their ephemeral disk overlays and boot seeds after
confirmed guest stop. Their serial diagnostics and job and cleanup receipts are
kept, and the slot is released only after its files and runner registration
are gone. Routine direct jobs do not create a retained guest disk archive.
Untracked fleet services are stopped and their disks archived before allocation.

```sh
python3 tools/fleet.py drain --host strix
python3 tools/fleet.py status --host strix
python3 tools/fleet.py resume --host strix
python3 tools/fleet.py qualify --host strix --ref ci/strix-push-validation --revisions /private/revisions.json
python3 tools/fleet.py uninstall --host strix
```

Drain blocks allocations while current jobs finish. Status observes the service,
heartbeat, guests, durable resources, queue, errors and reconciliation timestamp.
Uninstall stops fleet work and removes the manager service, preserving logs,
images and protective network rules. Qualification dispatches real workloads,
follows terminal states and retains logs. Its queue limit is 1800 seconds;
expired or ambiguous execution remains blocked. Mac coverage and the operational
scenario matrix are never inferred from green workload jobs. Existing receipt
collection remains available through `--receipts` with all exact revisions.

The Strix direct pilot applies the same budget independently to the fleet
filesystem and the thin pool. The first ordinary 24 GiB guest requires
46.75 GiB free, and a second requires 71.75 GiB. Each guest uses a 25 GiB allowance
for its full virtual disk, QCOW2 metadata, seed and serial log. Allow 4 GiB
for compression output, 2 GiB for other writes, and 15.75 GiB of remaining
space. Direct retention renames the stopped overlay on the same device.
The 26 GiB Core seed adds 2 GiB for each large guest, including a running
one. The separate third-slot floor stays at 99 GiB plus any large-guest
allowances. The root filesystem must independently have 30 GiB free and
the first slot still requires 13 GiB of available RAM. An unknown reading,
an unwritable pool, or pool metadata at 80% defers admission.

## Workloads and rollout

`tools/validate.py` is the shared push/qualification entrypoint. It executes
structural, artifact, reference, mutation, fixture, Python, Rust and JavaScript
checks where present. Rust tests and Clippy run offline. It prints the checkout
SHA, image/tool versions, command exit codes, elapsed times, artifact checksums
and remaining implementation gaps. Unimplemented builds are reported explicitly.
The fleet image includes the prepared x64 Temporal dependency and a guest-local Docker daemon, so its real integration suite runs in canonical fleet validation. Canonical validation now explicitly requires that prepared path and fails when its five required Temporal tests do not execute successfully. For local Temporal boundary-only evidence use `python3 tools/python_tests.py --temporal boundary`; this ignores ambient Temporal opt-in and reports integration not run, and cannot qualify the canonical aggregate. Other installed tests retain their platform gates. No host Docker socket is mounted.
Acceptance workflows keep their failing gates separately.

First qualify a platform `ci/*` push at its exact SHA, then all eight repositories.
Prove deliberate failure/fix, two-slot capacity and fairness, guest freshness,
registration cleanup, cancellation, guest loss, manager restart during work and
cleanup, drain/resume and incompatible architecture exclusion. Retain private
SHAs, job URLs, runner IDs, conclusions, logs, image IDs and peak usage. Merge
through existing rules, verify all eight actual `main` pushes, and update the
composition platform pin plus lockfile together after the platform merge. Only
complete observed Strix qualification authorizes startup and required checks.

## Local checks

`python3 tools/fleet.py image-status --host strix --image /private/candidate.qcow2
--image-manifest /private/candidate.json` reads candidate bytes and the manifest
without creating state, booting a guest or contacting GitHub. It reports every
configured lane, the actual image digest and the recipe digest. A matching Strix
image/recipe passes identity only; installed tooling, lifecycle faults and Mac
lanes remain unqualified. The command exits 2 even when byte identity matches.

Status now reports separately observed guest ownership and durable reservations.
An unavailable/stale/future heartbeat or inventory poll, missing guest observation,
guest loss, ownership mismatch or inventory error advertises zero available slots.
Draining also advertises zero availability. Uncertain/cleaning reservations remain
occupied after a fresh process opens the SQLite store. This readout does not change
the scheduler or reconcile resources. Reservations retain the requested commit/run
separately from any actual claimed job; old reservations lacking that metadata
remain explicitly absent rather than acquiring a fabricated source identity.

The bounded synthetic fault suite and deliberate source mutations run through
`python3 tools/validate.py`; `tools/check_fleet_lifecycle_mutations.py` independently
removes freshness, recipe and uncertain-capacity checks and requires assertion
failures. Real QEMU/systemd/GitHub operations are mocked in the manager unit tests;
the fresh-process SQLite tests exercise an actual local database. These checks
cannot qualify actual guest loss, cancellation, cleanup, isolation or fairness on
any target. Actual Strix and Mac observations remain required for issue #15.

```sh
python3 tools/validate.py
```

These local/synthetic checks do not certify live qualification or product
acceptance. Both Mac lanes and product release gates remain separate.

## Source-only isolated campaign guard

The [isolated campaign guard](ISOLATED_CAMPAIGN.md) implements durable capped
admission, retention accounting and exact observation checks in a separate
offline ledger. Its live entry point remains disabled: server assignment
enforcement and complete external-writer fencing are unavailable. Synthetic
checks do not qualify GitHub assignment or enable campaign execution. Ordinary
repository-queue behavior, workflows and operational state are unchanged.

### Strix direct-dispatch capacity

The optional root-owned `/etc/runspindle-fleet/enable-third-ordinary-slot`
selects three ordinary disposable slots for the direct dispatcher. It is
mutually exclusive with the light-slot profile. All three ordinary VMs have
four vCPUs, 6 GiB of guest RAM and a 7 GiB cgroup limit. Admission charges
unconsumed peer cgroup allowances and leaves 5 GiB of available host memory
in parallel mode. The three-slot disk reserve is 99 GiB, with a separate
30 GiB root floor. Workflow approvals and per-job labels still apply.

Activation requires a drained dispatcher, the matching installed host helper,
the dedicated slot 2 TAP and proxy, successful network preflight, and normal
guest isolation checks. The third slot remains usable for reconciliation after
the flag is removed. Rollback drains all guests before restoring the previous
helper, network and dispatcher revision. A scheduler test checks three-way
execution for both slot profiles. Host qualification requires overlapping
isolated guests and verified teardown on the deployed revision.

The Strix-only mixed profile uses the root-owned
`/etc/runspindle-fleet/enable-four-mixed-slots` flag in place of either
previous expansion flag. Slots 0–2 accept any configured memory tier.
Slot 3 accepts lightweight or slim guests. A fourth concurrent guest must use the slim tier. Admission caps the sum of guest
cgroup limits at 21 GiB and separately checks available RAM against the new
guest limit, unused peer limits, and a 4 GiB host reserve. The 30 GiB root
floor and 124 GiB four-guest storage reserve still apply.

The pinned Runspindle and Platform validation workflows use the 3 GiB
cgroup tier for quality, aggregation, and mutations. Runspindle component,
Platform Rust, and Core component also use it. The 4.5 GiB tier covers
Runspindle Rust and Platform component. Core Rust, auth and mutations, and
any unclassified job retain the 7 GiB cgroup tier. The guest RAM sizes
for those tiers are 2.5, 4, and 6 GiB respectively. The 2.25 GiB slim
cgroup with 1.75 GiB of guest RAM is restricted to pinned aggregates,
Runspindle and Platform mutations, and Platform Rust. When admission
rejects a job on RAM, the dispatcher looks for that smaller class.
If a fresh batch has enough RAM for four slim guests but would fall short
with an ordinary guest, the dispatcher can open with slim jobs for up to
two minutes, at most once every five minutes. It resumes normal ordering
as soon as all slots are assigned or the slim queue runs out.
Jobs may overlap guest boot after the launch has a verified cgroup.
GitHub registration is serialized per repository until the runner ID
is recorded in the host ledger. Jobs pass isolation, runner inventory,
and exact job identity checks before the listener starts. Changing the mixed
network while any slot is live is refused.
