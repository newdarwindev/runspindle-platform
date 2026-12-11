# Separately gated first-quality launch adapter

This is a **source candidate**, not a deployed entrypoint. There is no CLI,
sudo policy, installer, daemon, scheduling logic, fallback job, or automatic
next step. The sole supported outcome under a separately qualified wrapper is
one exact first quality job, 7 GiB cgroup, 25 minutes, one guest. Its issue
escrow expressly has no launch authority.

Before import, a deployment wrapper must independently pin and verify the
adapter's own complete bootstrap closure. Then pass the independently pinned
root-namespace and read-only code-tree descriptors, detached hashes for the
immutable root-owned launch approval, independently sealed escrow and complete
import manifest, and fixed root-bound observers. Check that workspace, own
lifetime, full reproducibility and runtime toolchain, including the standard
library and every import path, remain in the approved trust boundary. This
adapter verifies every installed file in the supplied closure, rejecting
extra files, cached bytecode, aliases, missing and changed files. The worker
must start isolated from arbitrary environment or site initialization; after
dropping privilege it may load only the pinned code closure plus the reviewed
system Python runtime. Keep the closure read-only and rooted while the worker
holds its exact fd. This code alone does not prove all transitive imports of a
not-yet-packaged production worker.

The separately packaged worker is **not included here**. It must implement the
fixed descriptor/approval protocol and independently reobserve exact GitHub
job and roster, image, live capacity, custody, lifecycle and worker identity
under the existing audited worker path *before* requesting permission over the
bounded inherited socket. The root observer independently rechecks those
inputs. The same reduced worker must prove kernel ownership of both exact
operational locks: shared custody FLOCK READ first, then exclusive manager
FLOCK WRITE, matching the existing worker State.lock() order. Do not take
either lock early in the supervisor or demand a custody WRITE lock. A
different lock mode is denied before the claim; no attestation callback can replace that proof. No-replace
claims preserve existing spent state and cannot be reset. A worker that dies
after the claim must not be retried. The wrapper must validate prior
cross-generation markers and identity-bound ledger history before admission.
No next result is scheduled here. Independently verify terminal assignment,
guest stop, payload disposal, runner removal and sealed custody; uncertain
reconciliation remains an operator action.

The tests use synthetic approval, roster and terminal data, real closed
files, an actual child, actual SCM credentials, shared custody and exclusive manager kernel locks, and a
durable no-replace scratch claim. They do not enter the root launcher, access
an actual workflow job, boot a guest, or qualify the missing packaged worker.
No protected artifact is installed by these tests.

```sh
python3 -B -m unittest tests.test_core_successor_launcher
python3 -O -B -m unittest tests.test_core_successor_launcher
```
