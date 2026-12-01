# Named Strix jobs on the direct route

Five active workflows on main still request the five generic Strix labels. Each
exact job below had runner ID 0. The deployed direct dispatcher has no entry for
these workflow IDs and cannot admit their generic labels. Historical runner
availability outside that dispatcher is unknown.

| Repository and workflow ID | Existing attempt 1 job | Current workflow blob | Proposed workflow blob and label suffix |
| --- | --- | --- | --- |
| Root `contracts.yml`, 417170491 | [142515927394](https://github.com/newdarwindev/runspindle/actions/runs/46611005627/job/142515927394), queued | `cdc2eb59fc48842e7546912866d1c27dbc861e95` | `95b12752120eafbe02935205d36c5ee44087685c`, `scaffold-structure` |
| Platform `platform-ci.yml`, 417167694 | [140724284558](https://github.com/newdarwindev/runspindle-platform/actions/runs/46063838318/job/140724284558), canceled | `fb2d8f86344b9900d38f798003a11f3df57816ba` | Held for ARM64 workload review |
| Core `rust-ci.yml`, 417164245 | [140699648701](https://github.com/newdarwindev/runspindle-core/actions/runs/46056344903/job/140699648701), canceled | `f5dad59bef9562bd76a7a23ed9da6ca87c318822` | `5f2f6b29acff1bd1ece851e2fd3d72cfc9f0e974`, `component-contracts` |
| Browser `browser-ci.yml`, 417165283 | [140691582826](https://github.com/newdarwindev/runspindle-browser/actions/runs/46053885545/job/140691582826), canceled | `22161feac4ed18e15474d7d8286592d1e6fc4eb4` | `ccaf690fd90f94ece4edfe06abce530cfac5fb55`, `scaffold-structure` |
| Refinery `refinery-ci.yml`, 417166395 | [142495718152](https://github.com/newdarwindev/runspindle-refinery/actions/runs/46605083400/job/142495718152), queued | `f76e74e5f13cfc9022a4c059492659fa9d10bba5` | `42f38eb89b6563ea3186a6389821d8766b415acc`, `scaffold-structure` |

Each proposed blob replaces only the `runs-on` line in its observed workflow.
For the scaffold jobs the replacement is:

```yaml
    runs-on: ["${{ format('runspindle-strix-direct-{0}-{1}-scaffold-structure', github.run_id, github.run_attempt) }}"]
```

Use `component-contracts` as the suffix for Core. The existing job names,
commands, workflow triggers, permissions, ten-minute job timeouts, and
required validation checks are preserved by the proposed line change.
The four x64 review branches pin each exact named workflow in its scaffold
checker. The existing direct validation workflow pins are retained.
The old jobs retain their original labels. The new label takes effect on
a future ordinary push at the reviewed source revision.

The owner action is to approve one reviewed dispatcher mapping for the four
x64 repository and workflow pairs. Use the existing named-job admission
rules for owner-authored same-repository main pushes. Bind each entry to its
reviewed workflow blob, exact GitHub job name and suffix. Keep the permission
boundary on manual dispatch pending separate approval. Review the source blobs
again if any workflow changes before rollout.

Root, Browser and Refinery run the same scaffold command as their required
quality partitions. Core's required partition uses a prepared Rust builder
with a feature set and command arguments distinct from the named job's raw
offline Cargo invocations. Verify Core's exact named commands and offline
closure before enabling that entry.

At Core main `49c01b12d58a27fe2673cc2fc2264a1e9e18de58`, the named job's
`Cargo.lock` has SHA-256
`216df163e47e5f8756267a2b62a162bcc3897f6a54aee0ddfc2eb971fcac70c6`.
The sealed x64 recipe installs a pinned archive in the runner's Cargo home.
Its manifest covers all 295 registry packages in that lockfile by checksum.
The single Git dependency matches the image's Host source pin
`a56e5d7c18611b07c1c28da425db7c14227b3e76`. The image preparation used a
different Core lockfile. On the intended guest, verify that the exact named
Cargo commands resolve the lock through that installed cache and run within
the existing timeout. The manifest comparison establishes input coverage.

Platform's named job invokes `python3 tools/validate.py`, which runs every
declared hygiene check. This includes the installed maintained-mutations
suite, whose default invocation requires Linux ARM64. Keep the current
workflow and its checker unchanged pending review of an owner-approved
Linux ARM64 environment and the complete named workload closure. A portable
suite does not satisfy the installed gate.

Require trusted exact-head assignment, successful execution, runner removal
and guest teardown on an ordinary run for each approved mapping. The existing
required aggregates and intentionally blocked acceptance gates keep their
current checks.

Console's manual visual candidate (workflow 422467398) also uses generic
labels and has no observed runs or approved dispatcher entry. The existing
digest-pinned Console npm cache contains the locked Playwright 1.58.2
dependency. Its embedded registry selects FFmpeg revision 1011. Review the
exact sandboxed Chrome binary and guest placement of the pinned video input
before requesting manual qualification.

## Dispatcher patches for review

Both patches target the exact dispatcher base
`8fe5d0511639fcbcc910c810d30b33463b53fe79`. Each was applied to a separate
temporary index and reconstructed its tested candidate tree. The patches
preserve the unpublished deployment history in the local checkout.

- [Named main-push admission](STRIX_NAMED_ADMISSION.patch) reconstructs
  `dee3e912d49a862f2142f334ed54dea2ff1f039f`. It adds the four exact
  repository and workflow bindings and tests the exclusion of the Platform
  full-hygiene job. Sixty-two routing tests and scaffold passed.
- [Capacity deferral evidence](STRIX_CAPACITY_JOB_EVIDENCE.patch) reconstructs
  `582453d8e0b9934881c5b1e16b32fd08143ccd9b`. It binds deferrals to the
  repository, run and job, and records the attempt after exact lookup.
  Sixty routing tests and scaffold passed.

Review these independently against the verified base. The approved workflow
pins and workload closures are prerequisites to enabling the named routes.

For review of all three dispatcher changes together, use the
[combined patch](STRIX_DISPATCHER_COMBINED.patch) on the same base. It
reconstructs `195e7a38751cbf035be68dc3b33d538849911617`. The capacity
diagnostic and ARM64 guard touch the same job lookup in their independent
patches. This version records the verified attempt before enforcing the
x64 admission guard. Scaffold and 64 routing tests passed with real GitHub
requests blocked during the tests.

This review belongs with [the existing runner lifecycle investigation](https://github.com/newdarwindev/runspindle-platform/issues/15#issuecomment-7308234896).
The Platform required-validation route is tracked separately in [#59](https://github.com/newdarwindev/runspindle-platform/pull/59).
