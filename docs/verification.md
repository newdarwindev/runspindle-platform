# Approved verification hygiene

Run `python3 tools/validate.py` from the repository root. `hygiene.json` is the
reviewed mandatory inventory: removing a checker file does not remove the check.
A required tool or input that is unavailable fails visibly; an inapplicable lane
must have an explicit reviewed reason in the manifest. Verification never installs
or silently substitutes dependencies.

## Provisioning and use

Provision the exact tools in `requirements-quality.txt` and the static-quality
configuration before verification; see `tools/static_quality.py` for version checks.
For a dedicated development environment, provision with `python3 -m venv /tmp/runspindle-quality`
and `/tmp/runspindle-quality/bin/pip install -r requirements-quality.txt`.
Select that environment on PATH for `python3 tools/validate.py`. Repositories with
`tools/quality-node/package-lock.json` also require an explicit provisioning step:
`npm ci --prefix tools/quality-node --ignore-scripts`. Provisioning needs registry
access; validation must not acquire packages. Review package/lock changes separately.
Do this as a separate, deliberate environment-preparation operation, not a fallback
inside verification. Existing fleet images may require a separately reviewed update.
Rust checks require the existing pinned toolchain and offline dependency cache.
No runner, permission, authentication, activation or storage policy is changed here.

Run `python3 tools/hygiene.py --preflight-only` for input checks only. A partial
receipt is not a completed validation. Lock inputs must be tracked and unchanged
relative to the index; intentional lock updates must be staged/reviewed. Observed changes to source bytes, HEAD or index between the before/after
verification snapshots fail. This optimistic boundary does not detect a mutation
restored between observations. Composition gitlinks must agree with its lock, without
upgrading them as a side effect.

## Reports and profiling

`.verification/evidence.json` and `.verification/report.md` are generated locally
and ignored by Git. They preserve source and base identity, check outcomes, missing
inputs, explicit N/A, checksums, timings and limitations. Raw process output and
argument values are not persisted; the manifest and command fingerprint identify
the command. Reports are not automatically uploaded, and no retention policy is set.

Profiling is report-only and identifies hardware. Initial workloads exercise offline
regression paths and are labeled validation workloads, not production benchmarks.
Wall time, child CPU and the explicitly process-wide child RSS high-water are recorded.
These are single samples without statistical thresholds; no provider-cost, native
performance or production-latency claim follows. Establish stable repeated baselines
on comparable hardware before proposing regression enforcement.

See [repository discipline](repository-hygiene.md) for PR body validation, generated
template checks, provenance, ownership and exceptions. Existing acceptance and
runner trust boundaries remain unchanged. No additional coverage floors, automatic
PR triggers, security scanners, cross-repository compatibility policy, retention
policy or UI quality policy is introduced by this change.

## Partition platform contracts (schema v2)

`validation-partitions.json` now declares the OS/architecture, qualification
status and image reference for every partition and the aggregate runner. The
image registry retains the existing x64 pins unchanged. `pinned` means those
reviewed validation input pins are available; it does not promote the candidate
image to full fleet, lifecycle or product qualification. Observed host platform
and instance metadata are comparison evidence, never qualification authority.

Mandatory Strix validation stays on pinned Linux x64 for all seven partitions
and the aggregate. The mandatory `mutation_2` job runs the explicit portable
mutation suite. Its real test executions must pass; skipped controls, missing
checks, wrong command receipts or a wrong architecture still fail. Portable
mutation evidence does not qualify a native installation.

Linux ARM64 installed mutation coverage is an explicit opt-in qualification,
outside the required Strix gate. Missing or unqualified
`arm64_installed_contract` means **not qualified**, not passed. On a separately
authorized disposable CI guest, use
`python3 tools/partition_validation.py arm64-installed` with the exact GitHub
source/run environment after a reviewed ARM64 image is pinned. The verifier
rejects absent or malformed pins, wrong observed OS/architecture and mismatched
image/closure metadata before running the unchanged installed suite. No
optional workflow or runner is started by this change.

Schema v1 manifests and receipts still fail closed. Schema v2 required receipts
bind the platform, image contract, exact source and run, and check inventory.
The aggregate still requires all seven partitions and rejects substituted or
extra ARM64 receipts. A fixture or successful portable run is not native ARM64
acceptance or evidence that a native image is ready.

## Explicit Temporal coverage

The `python-tests` command in `hygiene.json` selects required Temporal integration
and its prepared directory explicitly. `tools/validate.py` no longer activates
integration by probing directory presence. Missing preparation fails closed rather
than returning a green suite with five integration skips. The local command
`python3 tools/python_tests.py --temporal boundary` is separate, reports Temporal
not run and cannot satisfy canonical receipts. Installed ARM64 tests are unchanged.
See [Temporal selection and evidence limits](TEMPORAL_LANE.md#explicit-validation-selection).
