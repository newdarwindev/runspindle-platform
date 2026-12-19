# PR #107 Strix validation image candidate

- Candidate image: `sha256:233435fbd09b1ea3eb47a7caa373a623af984e7b12fa76504f5db6de5ccbfd67` at `/var/lib/runspindle-fleet/images/candidate-910aa7fd7bc1.qcow2`.
- Image preparation source: `910aa7fd7bc1c62ce4334df46a1aae75481210c2`.
- Controller digest: `71e64859b0e38992327194f5da43aabe573eee7cedcdde917a0a62d3ff7bbd79`.
- Recipe digest: `210d9a8f11b25e86bd15ccb4bf459e145bbe808011b68c84bda99b264dc6aae9`.
- Tool closure digest: `7c7d4ed4bf8a888fedb2e4e24954a760bef8343a9485c16b10927868bec0b4ee`.
- Rust closure digest reported by the guest image: `c7dab05d815875689c703035b132785d397916c00189854aadb11e7c68a51eb5`.
- The first exact quality job exposed a stale Rust closure pin; the policy now matches the guest image metadata.
- Candidate identity verification passed against the sealed bytes and manifest. Lifecycle qualification remains blocked pending independent installed-tool/offline-dependency observations, cancellation/guest-loss/restart/cleanup observations, and cross-job isolation/fairness evidence.
- This candidate is pinned only for validation at the exact job head. It is not promoted; `qualified.qcow2` and rollback images remain unchanged.
