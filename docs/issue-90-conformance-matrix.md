# Issue #90 dependency and packaging matrix

## Evidence boundary

At Platform base `da937c5b08ac8c310d226b432c5c46f673699739`,
`python3 tools/check_disposable_harness.py --output <receipt>` passed with pinned
CPython 3.14.8 on Linux x86_64: 23 tests, no skips, and all seven deliberate
mutations detected. `python3 tools/check_scaffold.py` and `git diff --check` also
passed. The run is synthetic harness evidence. The `DependencyDouble`, fake
transport, fake installer, in-memory service/process maps and four target names
do not establish upstream service compatibility or native package installation.
Exact receipt and source hashes are in `issue-90-conformance-evidence.json`.

## Dependency ownership and current pins

| Dependency | Component owner/reference | Exact source in this checkout | Conformance result |
| --- | --- | --- | --- |
| Temporal | `newdarwindev/runspindle-platform`; Core persistence contracts in `newdarwindev/runspindle-core` | `temporal/dependencies.json` | Pinned Linux arm64 development lane has separate local evidence; this synthetic matrix does not rerun or extend it. |
| OpenBao | `newdarwindev/runspindle-platform` secret/dependency composition | No selected exact upstream source or artifact pin in the distribution spec | Blocked; the harness entry is a synthetic double only. |
| PinchTab | `newdarwindev/runspindle-browser` | No selected exact upstream source or artifact pin in the distribution spec | Blocked; the harness entry is a synthetic double only. |
| KasmVNC | `newdarwindev/runspindle-console` passive-view integration | No selected exact upstream source or artifact pin in the distribution spec | Blocked; the harness entry is a synthetic double only. |
| Collector | `newdarwindev/runspindle-platform` telemetry | `telemetry/dependencies.json` and `telemetry/collector-sbom.json` | Existing synthetic file-export/privacy evidence only; native transport is not qualified by this matrix. |
| Langfuse | `newdarwindev/runspindle-platform` telemetry | `telemetry/langfuse-qualification.json` and `specs/langfuse-image-inventory.md` | Dependency preparation is blocked; service execution and backend persistence are not run. |
| DSPy | `newdarwindev/runspindle-refinery` evaluation | No selected exact upstream source or artifact pin in the distribution spec | Blocked; the harness entry is a synthetic double only. |

The generic `fixtures/harness/manifest.json` deliberately pins only the local
synthetic fixture payload. Its `synthetic-v1` values are not upstream versions.
The distribution spec says exact upstream versions and digests remain
unselected; this matrix preserves that boundary rather than treating fixture
hashes as product pins.

## Tested local behavior

- Dependency fault doubles cover healthy, unavailable, slow/timeout, malformed
  response, authentication denial and TLS denial. They are exercised for each
  named dependency and cleaned up after the call.
- The harness rejects unregistered and cross-run endpoints with sockets patched
  to fail. This proves its fake transport's deny behavior, not host/network
  namespace isolation.
- Cleanup runs cover ordinary exceptions, cancellation, SIGTERM and killed
  worker cleanup for disposable local temporary directories and fake resources.
- Packaging doubles validate target labels `linux/amd64`, `linux/arm64`,
  `darwin/amd64` and `darwin/arm64`; checksum, wrong-target, missing dependency,
  inventory, SBOM/notice, failed activation and interrupted rollback cases.
  These are dictionary-backed file, process and service adapters, not target
  binaries, OS services, or native install/uninstall tests.

## Supplemental macOS metadata check

On macOS arm64 with CPython 3.13.18, one focused test passed in both
directions. For each of `darwin/arm64` and `darwin/amd64`, the same validator
accepted a matching synthetic bundle, rejected a separately checksummed
bundle for the other architecture with `wrong architecture or OS`, then
accepted the original bundle unchanged. The fake adapter state stayed intact.

These two cases are separate from the 23 Linux tests and seven mutations
above. They exercise metadata validation only. No package was installed.
Run the focused test from the repository root with the following command.

```sh
python3.13 -B -m unittest discover -s tests -p test_disposable_harness.py -k test_darwin_architecture_refusal_preserves_manifest -v
```

## Still required for issue completion

Select and record exact upstream versions, source revisions, artifact digests,
notices and target compatibility for OpenBao, PinchTab, KasmVNC and DSPy. Run the
applicable pinned service matrix in the isolated stack, including actual TLS,
auth, unavailable and malformed-response boundaries with strict egress controls.
Validate built packages on supported macOS/Linux targets for wrong architecture,
corruption and interrupted rollback, and independently read back installed bytes
and service state. Native target, upstream-service, independent review and live
acceptance remain not run; issue #90 stays open.
