# Ordinary Strix custody survey and action packet

DOT-STRIX-20261212T0919Z-CUSTODY-SURVEY · No apply · Baseline `0fee0d2c53bd1521c193c1dc28617122d0e9869f`

**First protected prerequisite** is an independently authorized operator
with read-only system-manager visibility for the exact ordinary unit, its
launcher and all VM slots. Establish the current command, working directory,
running identity and ownership before any stopped survey. If unavailable,
leave the service unchanged. An observation of no QEMU processes cannot
certify an empty ledger or a free slot.

### First operator observation

In the existing authorized operator session, supply the independently
known ordinary service unit and expected working directory privately.
This first read reports only booleans. Stop if either is false. It neither
verifies the launcher bytes nor reads the command line.

```sh
python3 -IB - "${ORDINARY_UNIT:?}" "${EXPECTED_WORKDIR:?}" <<'PYTHON'
import json, subprocess, sys
unit, expected = sys.argv[1:]
if unit.startswith("-") or not unit.endswith(".service") or not all(c.isalnum() or c in "-_.@" for c in unit):
    sys.exit(2)
result = subprocess.run(["systemctl", "--no-pager", "show", unit,
                         "--property=LoadState,WorkingDirectory,ActiveState"],
                        capture_output=True, text=True, timeout=5)
fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
ok = result.returncode == 0 and fields.get("LoadState") == "loaded"
match = ok and fields.get("WorkingDirectory") == expected
print(json.dumps(dict(unit_observed=ok, workdir_matches=match)))
sys.exit(0 if match else 2)
PYTHON
```

Then compare the actual ExecStart and launcher files privately against
the pinned service and separate companion. Require positive management
and guest observations before considering any further operation.

## Reproduce without host access

Run in the isolated checkout with the retained packet. If absent, use the
[offline build checklist](durable-a5.md) first. No service, lock, image,
ledger, host selector, GitHub or secret store is accessed by this validator.

```sh
python3 -IB tools/serial_review/custody_survey.py --packet
python3 -IB -O tools/serial_review/custody_survey.py --packet
python3 -B -m unittest tests.test_strix_custody_survey tests.test_strix_custody_preflight tests.test_core_serial_preflight tests.test_core_successor_selector_publisher tests.test_strix_ordinary_companion tests.test_strix_ordinary_core_auth_image
python3 -B -O -m unittest tests.test_strix_custody_survey tests.test_strix_custody_preflight tests.test_core_serial_preflight tests.test_core_successor_selector_publisher tests.test_strix_ordinary_companion tests.test_strix_ordinary_core_auth_image
```

[Validator](../../tools/serial_review/custody_survey.py) · [Tests](../../tests/test_strix_custody_survey.py) ·
[Rollback inventory](rollback.json) · [Durable inventory](durable-a5.json)

| Reviewed input | Exact pin |
|---|---|
| Service source | `b155cfb035236cdc308e268c52ed97c0f4b0e304` |
| Support source | `ca221100fa41117f9d8e1b98b05acef885b0e7ff` |
| Launcher source from 3dd78ad7 | `0a477997ca514a8dfa0c4a48e5bbd7e3a187e22402e66daf9472360506505538` |
| Dispatcher | `00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c` |
| Prior writer participants | `90747dbc6064025dc38907900409e2c3bde5c80a92f5917b679d58b854e5577a` |
| Candidate writer participants | `fe54f8d677f7e5666925b64ac1aa3620bf1b88d31e78729f4204dcb67437f579` |
| Candidate support | `8aa0164d3a5475472e526e6412a71d2d79d7957f` |
| Candidate tar | `a617ce19f7466eef8958b964c7977ddce85203d509a5b3ee953f5adf83673b13` |
| Rollback tar | `07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df` |
| Survey packet stdout including LF | `3076e6fc0ae122952cf74e021f072502f4710f54412597d961681c0c0da51901` |

The launcher and two installed readers are separately measured inputs.
The service revision alone cannot establish them. The prior tar packages
the launcher from the review source and copies reader bytes from support.
Writer digests cover the source and external participant maps. Full policy
hashes also require the native lock path and identity. Keep live receipts,
paths, unit data and raw job observations outside source control.

## Observations by authority

* **Running, read-only.** Compare the named repository source leaves and
  revisions twice without importing them. Use documented systemd show
  observations of the ordinary unit, manager and VM ActiveState and MainPID.
  Compare the exact launcher, working directory and command privately.
  Check the dispatcher's slot cgroups and the pinned stage_image
  `require_no_guest_processes` observation. Unknown visibility, slot owner
  mismatch, nonzero PID, surviving cgroup, missing ownership, stale
  heartbeat or an unsettled row blocks a capacity claim. Use fresh
  authenticated read-only Actions results for the exact run, attempt,
  trigger, actor, head, workflow, blobs and complete roster. A 404 for the
  next attempt is a point-in-time observation only.
* **Existing service identity, separately authorized.** The
  [official preflight](../STRIX_CUSTODY_PREFLIGHT.md) takes a shared
  custody lock, calls native admission twice around a full image hash,
  and rechecks dispatcher bytes. Its current CLI has no short mode. The
  ca221100 library's `verify_bundle` uses a sealed image stamp and manifest
  digest. `verify_admission` adds cohort and reference checks. Both need
  protected custody, and the shared locker opens the lock read-write.
  Neither supplies an independent current full-byte digest by itself.
  Do not replace the CLI's hasher or read the protected paths directly.
* **Stopped and fenced.** Require authoritative ownership, no active or
  uncertain resources, no queued mutation, independent guest disposal,
  runner removal, retained-reference and archive evidence. The pinned
  fleet status command constructs writable State and can change directory
  and database permissions. Its preflight can also probe a guest and write
  status. Neither is an eligible no-write survey. Require authorized
  read-only ledger and ownership observations. Never infer capacity from
  a zero advertised slot count.

For an independently approved full-read window only, the existing service
identity can use the following command with the canonical dispatcher
already verified by the custodian. Do not run from this offline packet.
Its installed V1 verifier cannot approve the successor.

```sh
python3 -IB tools/strix_custody_preflight.py \
  --dispatcher "${VERIFIED_DISPATCHER:?}" \
  --dispatcher-sha256 00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c \
  --image-sha256 a5db32338fd6721c53e5b5078d82220c4186181a25da28b6aee726787f632cd0
```

## Private stopped comparison

The operator supplies two independent, fresh stopped observations. Use
canonical ASCII JSON with sorted keys, compact separators and one final
LF, at most 16 KiB total. The top level has exactly `first` and `second`.
Each row contains the flat `pins` fields from the packet, independently
measured for the current installation and candidate view. Leaf hashes
cover canonical relative-name-to-SHA-256 maps from both inventories.
Each row also contains every field below.

* `BOUND` in the validator defines the original lock identity, exact
  manifest bytes, original receipt bytes, complete original policy and
  legacy boundary hashes. Hash identities and policy as native canonical
  JSON with LF. The detached baseline SHA-256 covers just this five-field
  digest map in the same encoding. Obtain it from independently reviewed
  prior custody evidence. Never derive trust from either new observation.
* `STABLE` contains SHA-256 digests of ledger identity, all committed claims,
  manager identity and unit definition. Use the same approved private
  encoding for both reads. Require positive, independent evidence for
  every boolean in `OBSERVED`, including freshness and fencing.
* Feed the observations over stdin to
  `python3 -IB tools/serial_review/custody_survey.py --compare "${BASELINE_SHA256:?}"`.
  Exit 2 means stop. Exit 0 only confirms structural agreement. The
  checker cannot authenticate the observer, its clock, the baseline or
  its assertions. It cannot authorize publication or print raw input.

## Release decision and rollback

The [serial compiler](../CORE_SERIAL_PREFLIGHT.md) consumes a different
historical cohort. [E4 readiness](../CORE_SUCCESSOR_ROOT_READINESS.md)
has no publication mode. The [issue operator](../CORE_SUCCESSOR_ISSUE_OPERATOR.md)
and [publisher](../CORE_SUCCESSOR_SELECTOR_PUBLISHER.md) require first-quality
escrow and an E3 predecessor. The ca221100 stager handles a fresh write-once
namespace only. The deployment acceptance gate is blocked. None supplies
an ordinary durable installation and switch. A signer alone cannot supply it.

1. Stop on any drift or missing evidence. Obtain separately reviewed
   authority for a fenced installer, isolated canonical policy view and
   protected reader binding. Preserve the original configuration, unchanged
   a5, qualification, manager lock, ledger and independent witness.
2. Follow the [exact durable checklist](durable-a5.md) only after those
   prerequisites. Verify package and transition signatures with distinct
   enrolled identities, revocation and time checks. Reconcile, stage,
   independently reopen, verify the entire paired configuration, activate
   selection last and reopen again. Require custody then manager then
   SQLite ordering, one 7 GiB slot, fresh grant and exact job signatures.
3. On ambiguous publication or teardown, fence and preserve both histories.
   No automatic retry or fallback. Authorized retirement from active needs
   its own valid envelope and released references. Verify retired on restart,
   restore the complete original configuration, recheck the original
   admission and retain every claim. Never rewind the ledger or selector.
4. Actual acceptance requires an ordinary fresh exact-head Core attempt,
   all 13 expected jobs picked up and passing, independent guest and runner
   cleanup, then sequential qualification of remaining lanes.
