# One diskless Strix probe

DOT-STRIX-20261212T1053Z-CLEAN-CI-CANARY · Platform main
`da937c5b08ac8c310d226b432c5c46f673699739`. Scope is synthetic Linux
boot qualification only. No CI runner, service, installation or enrollment.
The incumbent and its signed image remain the rollback baseline.

## Reproduce the safe checks

In a private isolated checkout with Python 3.11+, PyYAML, Linux pidfds,
memfd seals, GNU cpio and gpgv, run from the repository root.

```sh
export TMPDIR="$PWD" PYTHONDONTWRITEBYTECODE=1
python3 -B tools/check_scaffold.py
python3 -B -m unittest tests.test_strix_vnext
python3 -B -O -m unittest tests.test_strix_vnext
```

These checks list an in-memory synthetic archive, reject unsigned metadata,
exercise actual descriptor seals and time out one owned sleep child while
preserving an unrelated child. A pipe-based QMP transcript tests the
paused-start handshake and rejects a foreign UUID, missing shutdown and
guest reset. No test launches a VM. The test fixture
archive SHA-256 is `4d250abaa7fbf4acec7f657137e9652d6d725f14dfe4bf9a131448d18604944d`.
It contains placeholder bytes and cannot serve as a boot receipt.

## Offline image contract

[Recipe](../../tools/strix_vnext/image.py) consumes two amd64 inputs.
Obtain only from the Debian distribution under separate existing authorization.
No software is installed into the host. No packages are redistributed.

| Origin | Exact binary | SHA-256 |
| --- | --- | --- |
| [Debian security](https://packages.debian.org/trixie/amd64/linux-image-6.12.118%2Bdeb13-cloud-amd64/download) | linux-image-6.12.118+deb13-cloud-amd64 6.12.118-1 | `07f23ba1de88377d700e1e2f5b2ee495ff89b0d0bb73fdbd3eac8f6b27609b9a` |
| [Debian](https://packages.debian.org/trixie/amd64/busybox-static/download) | busybox-static 1:1.37.0-6+b9 | `598a3fd92bdafc34cd81196b2952ad36e910e47a4ecf162f8ce5e8e262598e53` |

Use one private input directory, with subdirectories trixie-security and
trixie. For each repository retain dists/SUITE/InRelease,
dists/SUITE/main/binary-amd64/Packages.xz and the exact INPUTS pool file
under their basenames. Origins are https://security.debian.org/debian-security/
and https://deb.debian.org/debian/ respectively. Preserve upstream licenses
and provenance with the private inputs. Verify existing distribution trust
against [Debian archive fingerprints](https://ftp-master.debian.org/keys.html).
The recipe uses the existing archive keyring only. It checks the suite
signer, time, index size and SHA, package tuple and pinned bytes before
reading the two payloads. Expired metadata or package rotation blocks this
revision. Never float a version or suppress signature checks.

Only inside the authorized resource envelope, independently reproduce
`image.build(absolute_private_path, trusted_unix_seconds)` twice against
the same metadata and audited tools. Compare the kernel, fixed-order
zero-time newc and canonical manifest bytes. Pin the manifest SHA-256
independently of the launch. Reproducing the assembly from authenticated
binaries makes no claim about rebuilding upstream binaries from source.
Authentication of a distribution package alone cannot approve a CI image.

## One-shot lifecycle and stop condition

[Probe](../../tools/strix_vnext/canary.py) exposes only an in-process
`probe(supervisor, inputs)` boundary. There is no local lock substitute,
bare QEMU command or positive default. Require an already authorized
unprivileged supervisor before building or booting. It must do all of the
following.

1. Atomically reserve once for the unique owner under shared fleet custody
   then manager, excluding any incumbent guest. Independently measure
   private workspace, disk, RAM, actual tool identities, time and approved
   image. Hold the slot through reconciliation. Enforce one isolated
   scope with at most 7 GiB and a 190-second outer deadline including
   bounded cleanup, inside the 25-minute ceiling. Fail closed on contention.
2. Return fresh check_limits measurements before assembly and launch.
   lease.spawn must return the direct Popen child born in that bounded
   scope with no inherited secrets, network or host shares. Independently
   verify owner, UUID, PID lifetime and scope in lease.owns. Reject stale
   or unowned processes. Never kill by process name or recovered PID.
3. The probe passes two sealed anonymous descriptors. A fresh in-memory
   root is the only writable guest layer. No disk overlay or NIC exists.
   The guest checks loopback-only interfaces and hashes a per-run challenge
   in RAM. Start paused. The parent negotiates QMP on anonymous stdio
   pipes, checks query-uuid against the reserved identity before cont,
   and requires a guest-shutdown event plus clean process exit. Serial
   uses a separate bounded pipe via the child's stderr descriptor.
   A reset, truncated monitor response, missing event or timeout fails
   even with the correct challenge. A console result is a synthetic functional
   observation, never remote attestation.
4. Require lease.empty before release and supervisor.reconciled afterward
   on success, failure and cancellation. Independently inspect the scope,
   guest identity, slot, descriptors, runner inventory and workspace.
   The supervisor must handle spawn uncertainty and parent death, fence
   unknown ownership across restart and retain sanitized evidence.
   No automatic retry. Any failed observation blocks acceptance.

The reviewed main backend uses a privileged host helper and its local
State lock alone cannot prove exclusion against the deployed custody
domain. No matching authorized unprivileged supervisor was verified here.
No boot, authenticated image build or production cleanup pass is recorded.

## Native workflow boundary

[Inactive example](core-validation.yml.example) targets Core
`8fd353625fb7724ae0aadd4b6ff16a36b4b3c898`, workflow blob
`744358f5cf2653f7bb39d38323b9331271967e7d`, partition blob
`5adb7a992f9d10dbc836f5af6c15e6db4a40173c`. The test compares a canonical
projection of trigger, permissions, concurrency, names, dependencies,
timeouts, checkout and receipt wiring with the pinned original.
Keep explicit job outputs so the five auth receipts remain distinct.
GitHub schedules all eleven roots, then mutation_2 after auth success,
and always evaluates all seven partition results in the required aggregate.
The aggregate fails on missing, mismatched or unsuccessful evidence.

The unconfigured pool variable is routing only. Before any future use,
require independent trusted-source admission, single-job ephemeral
registration, no public fork access, approved image bindings, one globally
enforced slot and independent teardown before reuse. No registration
credential enters a workload. Preserve the existing Core guest identity
and validation tools. The synthetic RAM image cannot run this workflow.
Keep this example outside active workflows. No promotion before a fresh
exact-head 13/13 and external cleanup, then sequential lane qualification.
