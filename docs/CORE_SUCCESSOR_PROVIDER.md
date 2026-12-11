# Additive E4 custody provider candidate

This versioned provider is separate from E3. It uses the historical ABI
name only in a fresh closed interpreter; the unchanged worker's type
lookup sees the actual new provider. The trusted loader references only the
two exact already-pinned legacy maintenance/generation helper objects, never
substitutes the older gate. The binder reads the external immutable E4
activation, exact imported State and worker source, and both selectors under
the original custody lock. It never creates the activation or opens the
ledger by itself.

At worker and reservation time the provider independently verifies the v1
admission, protected image/manifest/receipt, actual old writer policy and
exact imported verifier and State. It reads the separately hashed E3
selector solely as preserved provenance, requires a different E4 selector
and record, a distinct approved first-quality job, and an authenticated
new durable claim from the existing worker callback. Both pure proof checks
must match, with the same new selector and claim. No older gate, old
activation, read-only report, test marker or other job can act as authority.

Source candidate only: production packaging must add the prior frozen
pure contract and trusted original State bytes to an independently reviewed
closed ABI; verify the exact V1 custody helper identities, operational
lock and immutable evidence; construct, review and independently seal the
new real selector/writer/activation and supply root-bound entry/observers
and action-time approvals. This branch does not write or publish any of
those protected files. Only an approved separate launcher may ever invoke
the active path.

The tests rederive both real pure transition proofs using frozen synthetic
v1 physical evidence and the new provider under the unchanged worker's
actual ABI; no deployed asset, service, credential, runner, or job is used.
A production seal or a live run is not proven by these tests.

```sh
python3 -B -m unittest tests.test_core_successor_provider
python3 -O -B -m unittest tests.test_core_successor_provider
```
