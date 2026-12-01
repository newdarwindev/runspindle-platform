# Named Strix jobs on the direct route

Five active workflows on main still request the five generic Strix labels. Each
exact job below had runner ID 0. The deployed direct dispatcher has no entry for
these workflow IDs and cannot admit their generic labels. Historical runner
availability outside that dispatcher is unknown.

| Repository and workflow ID | Existing attempt 1 job | Current workflow blob | Proposed workflow blob and label suffix |
| --- | --- | --- | --- |
| Root `contracts.yml`, 417170491 | [142515927394](https://github.com/newdarwindev/runspindle/actions/runs/46611005627/job/142515927394), queued | `cdc2eb59fc48842e7546912866d1c27dbc861e95` | `95b12752120eafbe02935205d36c5ee44087685c`, `scaffold-structure` |
| Platform `platform-ci.yml`, 417167694 | [140724284558](https://github.com/newdarwindev/runspindle-platform/actions/runs/46063838318/job/140724284558), canceled | `fb2d8f86344b9900d38f798003a11f3df57816ba` | `da977da2fc0159fc87d33ff0cdbd026c084ed09a`, `scaffold-structure` |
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
This branch stages the Platform workflow change and its exact SHA-256 in the
scaffold checker. The other four repositories also pin the direct validation
workflow in their scaffold checker. Extend each checker with the exact SHA-256
of its reviewed named workflow before moving that workflow to the direct lane.
The old jobs retain their original labels. The new label takes effect on
a future ordinary push at the reviewed source revision.

The owner action is to approve one reviewed dispatcher mapping for these
five exact repository and workflow pairs. Use the existing named-job admission
rules for owner-authored same-repository main pushes. Bind each entry to its
reviewed workflow blob, exact GitHub job name and suffix. Keep the permission
boundary on manual dispatch pending separate approval. Review the source blobs
again if any workflow changes before rollout.

Root, Browser and Refinery run the scaffold checker. Platform also runs its
contract validator, and Core runs offline Rust tests and lint. Before enabling
each entry, match that job's commands to the sealed x64 image and its offline
tool closure. Require trusted exact-head assignment, successful execution,
registration removal and guest teardown on an ordinary run, one representative
per distinct image and workload at a time. The existing required aggregates
and intentionally blocked acceptance gates keep their current checks.

Console's manual visual candidate (workflow 422467398) also uses generic
labels. Its capture requires exact cached Node dependencies plus sandboxed
Chrome and video tools. The current workflow has no observed runs or approved
dispatcher entry. Review its own image and tool closure before requesting
manual qualification.

This review belongs with [the existing runner lifecycle investigation](https://github.com/newdarwindev/runspindle-platform/issues/15#issuecomment-7308234896).
The Platform required-validation route is tracked separately in [#59](https://github.com/newdarwindev/runspindle-platform/pull/59).
