# Ordinary Strix release handoff

DOT-STRIX-20261212T0837Z-RELEASE-HANDOFF · **Offline, inactive, unsigned source candidate**

The [prior package](layout-v2.md) tested the new State with a mocked Git
response for ca221100. Its dispatcher would reject an actual changed support
checkout. This separate candidate supplies a reproducible child of ca221100
and checks the real Git HEAD and porcelain status through the worker.
Production release remains blocked at the write-once generation boundary.

## First runnable review

From the isolated Platform checkout, with the supplied read-only review
inputs still available, reproduce the review and verify the prerequisite
against the original offline support repository.

```sh
python3 -IB tools/serial_review/handoff_v2.py --retain
python3 -IB -O tools/serial_review/handoff_v2.py --retain
git --no-replace-objects -C /tmp/strix-integrated-review.N9MjT9aV/support bundle verify "$PWD/.verification/release-handoff/support.bundle"
sha256sum .verification/release-handoff/*
```

[Detached handoff](handoff-v2.json) · [Builder](../../tools/serial_review/handoff_v2.py) ·
[Independent comparison](../../tools/serial_review/handoff_fixture.py)

Each run builds twice, restores the delta in a second parent-only Git repository,
checks the tree and exact State, then runs the signed and rollback fixtures.
Retained files are read-only local outputs, excluded from Git. No checkout of
the successor into an existing worktree is needed.

| Review object | Exact identity |
|---|---|
| Support parent | `ca221100fa41117f9d8e1b98b05acef885b0e7ff` |
| Offline successor commit | `96834a6170b13d089c9ad117a9c4879b61367fde` |
| Successor tree | `29f6d9cbebcfe7ffd8fa148620e8900603fbafa3` |
| support.bundle SHA-256 | `026db4a7fe58b69c455a3471209df6c40548d5a22e47dc87f0bc93a0b9d7bcda` |
| support.diff SHA-256 | `239f65914354c95b5154b2e9bf31af109219ad6c69fb79d5e1303f99b37b98b0` |
| handoff.tar SHA-256 | `4d2d384ddc816d207d1397fbed34de6316d4f7722c36d1fb6b4ca5d3599d2c5c` |
| handoff.json SHA-256 | `79b3b08b126bdf883117dbc41d21b26a50191e85723ad1ceab0c0f0a9ef96482` |
| rollback.tar SHA-256 | `07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df` |

The deterministic Git identity and timestamp are fixture metadata. Only
`tools/runner_fleet/state.py` changes against ca221100 (+52, −1), using the
exact reviewed State from 15d9e4c. Against the 15d9e4c tar, only the internal
manifest and two pin lines change. The dispatcher pins the new support commit
and the launcher pins the resulting dispatcher. The 7c6609d signature code,
support backend, single_probe, generation verifier and eight a5 pins stay fixed.
The existing service support path remains in the source. Any path or source
change requires rebuilding the digest chain and repeating qualification.

## Policy and receipt reconciliation

| SHA-256 input | Predecessor | Successor |
|---|---|---|
| Dispatcher | `00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c` | `63044b303a1366e11914e74847f658198a16921cee8718674fa9ff61e170efbf` |
| State | `a92832f4eb57be8dc224c272106efd1c613d66aa2c2066e2b9df65f436b83bdf` | `953f450011f38affeb0e6722dd5d173012de96516f93236fa21a984559f6e664` |
| Writer participants only | `90747dbc6064025dc38907900409e2c3bde5c80a92f5917b679d58b854e5577a` | `142ea80ce74b31ce3b850c7c752b690e1e6b8a532870949d97148b505e8c1fc1` |

The stable writer digest covers canonical source_participants and
external_participants together. The archive writer in both maps must match
the installed archive adapter. Only State and dispatcher differ. The full
policy additionally contains protocol, version, absolute lock_path and
lock_identity. Hash the complete native canonical JSON including LF for
writer_policy_sha256. The protected lock inode and installed writer evidence
are unavailable offline, so the two production hashes remain null.

The field inventory in the detached handoff follows the support module's
`ordinary_generation.certificate` version 1, namespace
`ordinary-generation-v1`. Its directory identity, exact custody lock,
legacy cohort boundary, image and manifest stamps, manifest hash and image
digest must remain fixed. Only the writer-policy hash differed between
the two independently computed certificates in the same scratch directory.
The issuer and worker used ephemeral Ed25519 signatures. The native
qualification receipt is a separate artifact.

Full synthetic SHA-256 observations from one paired test run follow. They
change with scratch paths and file identities and cannot be used as pins.

| Fixture | Normal | Optimized |
|---|---|---|
| Old policy | `98cd7ea9a00825db6ee51085353edbc85336d9bad43f84a61b05c10c2da58cee` | `a38f44c467bb83e5860532de5454af81370eecb02f4bc48f0967d12646b66030` |
| New policy | `dc807ce0b5c06086368c50bf2c43689678791b4f9f701664ef09e63ea4d67dfb` | `ab2092c8bc7c0a7c1bbff58d92f9ea2a3ad876cd6c89b248ef08baa6658e7a88` |
| Old receipt | `dd19138cf0b65110918b2a46e72f41493e1fbdd4753aec0a8d7698a38a5f7702` | `2fb3f0365b4561dc7222ebfa9946bb4361f5348beab6880f1a099260d41dc227` |
| New receipt | `333ea9bf56e04dbfd8a5056b7bcb158a55b252ba6405c43043c54a408b406dac` | `964660adae2c259c1f05029f9f7ee2f5eac8a5eba5c83681055adc6b51fb0ee7` |

## Official route and remaining gate

Read-only review of ca221100's `docs/STRIX_ORDINARY_GENERATION.md` and
`tools/runner_fleet/stage_image.py` found only fresh, digest-addressed
publication. The no-apply CLI returned blocked (2). The stager refuses
existing image or manifest destinations and publishes qualification last.
The [Platform deployment gate](../../.github/workflows/deploy.yml) returned
blocked (78) when its local check ran. The [E4 publisher](../CORE_SUCCESSOR_SELECTOR_PUBLISHER.md)
is limited to a different one-job contract. No installed route was queried.

The first protected prerequisite is an independently reviewed, authorized
transition for the **existing** a5 namespace that can preserve the original
receipt and enforce the successor at both worker and State gates. No such
ordinary publisher was found in the pinned sources. A sibling receipt
alone is ignored. Do not overwrite qualification.json, edit the installed
writer policy in isolation or restage the donor. The custodian must verify
the full installed source and adapter closure, unchanged media, ledger
boundary and lock under the existing custody procedure, and provide an
approved matching policy/receipt pair. The [authorization prerequisites](ordinary-v2.md)
remain separate. The [official preflight](../STRIX_CUSTODY_PREFLIGHT.md)
needs independently verified installed paths and bytes on the target.

The rollback test restored the original fixture pairing after synthetic
teardown and retained the committed claim. A separate original State process
verified all thirteen claims and the entire ledger dump. For protected
rollback, freeze admission, reconcile uncertain effects and restore only
the independently verified prior configuration as a unit. Preserve both
generations and the same ledger. Never reset claims.

## Checks

Per mode, 20 successor cases and 9 rollback checks passed, including the
dirty-tree refusal, old-policy receipt refusal through worker and State,
matching receipt acceptance and original pairing readback. The original
58 layout executions and 104 baseline cases also passed in both modes.
These counts include repeated controls across different packages. Scaffold
passed. Existing fleet tests emitted unclosed SQLite ResourceWarnings.

The watcher and fork boundary, GitHub GETs, ownership and immutable flags,
physical a5 hash, runner disposal, network and budget observations remain
fixtures. Git HEAD/status, source hashes, native generation validation,
custody and manager locks, SQLite claims and rollback use real interfaces.
No production key, image, selector, service, workflow or saved goal changed.
