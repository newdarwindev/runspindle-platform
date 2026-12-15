# Guarded existing-a5 installation

DOT-STRIX-20261212T0931Z-GUARDED-INSTALLER builds on c0d10687 and
0fee0d2c. The [survey](custody-survey.md) identified no ordinary matched
switch in the first-quality publisher or fresh image stager. This operator
uses the existing maintenance no-replace publication, State, admission,
signature and durable transition interfaces. Both input archives retain
their execution and installation denials. They supply reviewed source
bytes only. Installation needs separate protected approval for the exact
materialized configuration and each operation.

## Reproduce without authority

Use the [durable packet](durable-a5.md) and its exact original inputs in
the isolated review checkout. Run from the repository root.

```sh
export TMPDIR="$PWD" PYTHONDONTWRITEBYTECODE=1
python3 -IB tools/serial_review/install_review.py --packet
python3 -IB tools/serial_review/qualify_install.py
python3 -IB -O tools/serial_review/qualify_install.py
python3 -B -m unittest tests.test_strix_guarded_install tests.test_strix_custody_survey tests.test_strix_custody_preflight tests.test_core_serial_preflight tests.test_core_successor_selector_publisher tests.test_strix_ordinary_companion tests.test_strix_ordinary_core_auth_image
```

Repeat the unit command with -O. The first command reads only fixed review
files. It imports neither the writer nor State. Qualification reconstructs
the package, exercises the Linux directory exchange in scratch and reopens
the ledger with the previous reader. The fixture uses ephemeral signatures,
simulated protected ownership and seals, private file views, an offline
worker and synthetic teardown. It cannot certify the host, live import
mapping, storage crash behavior, production authorization or CI.

| SHA-256 | Object |
| --- | --- |
| `66136318a286a6c6c931dea668174aadcb26cf864b9ef1fa1d046dc4a7d04311` | canonical installer source inventory |
| `ce2d18f52d4ae73a4d3ff7831a55eb91ccac0147305aa4db6a503008b173d1c7` | packet pin map |
| `a617ce19f7466eef8958b964c7977ddce85203d509a5b3ee953f5adf83673b13` | candidate, support 8aa0164d3a5475472e526e6412a71d2d79d7957f |
| `07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df` | rollback, support ca221100fa41117f9d8e1b98b05acef885b0e7ff |

## Offline preflight summary

From a separate review checkout containing the pinned packet, run:

```sh
python3 -IB tools/serial_review/preflight_summary.py
```

The report shows PASS, MISSING, or INVALID and the first next action. For
independently gathered evidence copies, see `--help` for the optional survey,
detached baseline, and stage observation inputs. PASS means structural or
digest consistency only, not native evidence, signature verification, or
release authority. The wrapper never emits a signing digest, always exits 2,
and performs no installation. All protected steps below still apply.

## Protected prerequisite and first action

An independently approved stopped operator must authenticate this source
inventory and bootstrap before import. The supplied active-unit observation
does not establish a fence. Keep **all** writers and automatic restarts
durably inhibited across process exit and reboot. Independently reconcile
guests, slots, registrations, teardown and pending mutations. Require the
original sealed image and receipt, same custody lock, ledger and manager,
two verified native anchors and an independently retained witness as in
the durable checklist. Refuse drift. No signer, namespace setup, fence,
unit control or host discovery is included here.

1. Qualify an empty trusted 0750 fleet-group directory
   `ordinary-a5-install` under maintenance.trusted_root on local storage
   supporting immutable files, directory fsync, no-replace and exchange.
   Independently qualify both complete layouts on b155cfb035236cdc308e268c52ed97c0f4b0e304
   with the pinned support bundle, Git metadata, unchanged dependencies
   and canonical paths. Provide a private candidate policy view for the
   stopped native State under the **original lock inode**. Keep it separate
   from the selected service view. Never rewrite the existing policy or
   receipt in place.
2. The service bootstrap must resolve the whole selected configuration
   through one directory, `ordinary-a5-install/pair/current`. Before pair
   publication inspect the original deployment. Thereafter project all
   service, support, installed and writer-policy.json leaves into fresh
   canonical views from current. Resolve again after exchange. Stale bind
   mounts, independent per-file switches, symlinks and byte-identical
   copies fail the inode checks. The verified bootstrap owns the projection
   and clean revision check including imports outside these leaves. If
   this projection cannot be provided, stop before staging.
3. Supply exact candidate native modules and a freshly opened State.
   Use separate native package and transition pins, clock, measurement,
   revocation, ledger, independent quiescence and release readers. Verify
   both signed transitions and rollback availability before approving
   stage. Retain valid retirement authority for recovery. Supply a third
   independently pinned Ed25519 release identity for installer tickets.
4. Collect two fresh [custody survey](custody-survey.md) readbacks with
   the original and candidate views measured separately. The first and
   second rows describe the same pinned pair, including the preserved
   predecessor even after exchange. Check selected state separately with
   View. Pin the detached baseline from the original qualification.
   Run the following read-only request command on the independently
   assembled canonical observation, then have the authorized signer
   verify the full preimage and sign the returned digest with the native
   issue_release interface and a short expiry.

```sh
python3 -IB tools/serial_review/install_review.py --request stage < observation.json
```

Each field is a nonzero lowercase SHA-256. Use sorted compact ASCII JSON
with final LF, at most 4096 bytes. The schema is exactly the following.

| Field | Measurement |
| --- | --- |
| root | hash of canonical native directory_identity of the installation directory |
| fence | independently retained, live stopped-fence generation digest |
| record | approved durable transition record digest |
| lock | hash of canonical held policy lock_identity |
| receipt | original receipt bytes hashed unchanged |
| prior_policy, next_policy | respective full canonical policy hashes including lock |
| ledger | hash of UTF-8 SQLite iterdump lines joined with LF, no trailing LF |
| survey | hash of canonical first and second readbacks accepted by custody_survey.compare |
| installer | source inventory digest from --packet |

In the survey use the durable ledger pin, manager_identity as the hash
of canonical [absolute path, device, inode] for manager.lock, and claims
as the hash of canonical arrays of all control key/value pairs ordered by
key. Preserve the independent unit definition digest. A request digest alone
confers no authority. The protected operator must verify claims against
the retained history before signing. Never infer live claims from fixtures.

## Invocation and recovery

The verified single-threaded operator imports guarded_install as gate and
the candidate runner_fleet.ordinary_generation as generation. Supply
Operator.state, rollback and candidate archive bytes, detached baseline
digest, signature bytes and four read-only callables. install_pin returns
the independently verified current Pin. fence fails on lost inhibition.
observations returns the two fresh canonical rows as bytes. view returns
gate.View with verified support revision, clean boolean, complete leaf
name to canonical Path map, original lock and receipt Paths. These readers
must work inside existing custody, manager and transaction scopes without
reacquiring them. The direct CLI deliberately refuses unbound calls.

```python
with generation.protected(gate.bind(readers)):
    phase = generation.reconcile(operator.state)
    if phase != gate.check.STEPS[action][0]:
        raise RuntimeError("keep fenced")
    rc = gate.main([action], operator)
    if rc:
        raise RuntimeError("keep fenced")
```

Begin with action `stage`. After each action independently reopen State
and both histories and verify the selected view, unchanged receipt, ledger
and claims. Require a new signed request for every row below. The gate
holds custody throughout and takes manager before SQLite, releasing manager
before native advance acquires it. All returns keep the fence in force.

| Action | Required entry | Verified exit |
| --- | --- | --- |
| stage | original, empty install root, original view | sealed pair published once, original selected, staged |
| cutover | staged, original selected, unused switch | durable switch.once, atomic exchange, successor readback, active witness last |
| undo-switch | staged, successor selected, consumed switch | original selected, staged, switch stays consumed |
| rollback | active, successor selected | retire first, exchange back, original selected and retired |
| finish-rollback | retired, successor selected | original selected and retired |

Any mismatch, incomplete copy, failed sync, unexpected marker, stale
authority or unknown acknowledgement requires continued fencing and
preservation of evidence. Use a recovery row only after independent proof
of its exact entry and storage durability. Divergent histories, pending
trees and unsupported combinations need separate adjudication. Never
delete markers, rewind SQLite, retry activation or fall back automatically.

Before separate restart approval verify the selected native launcher,
support and installed identities and signed active admission, or original
admission on rollback. Expect downtime during the fence. Preserve the same
a5 image, original cohort, one 7 GiB slot and every claim. A fresh signed
ordinary attempt and independent cleanup remain separate requirements.
