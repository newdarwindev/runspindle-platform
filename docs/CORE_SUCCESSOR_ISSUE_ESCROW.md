# First-job additive successor issue escrow

This candidate implements an unregistered root issue adapter with an
issue-only output. It contains no production entrypoint, sudo grant,
installer, signer, launch API, selector writer, or self-authorization.
None of the existing one-use generations may invoke it as inherited
authority. Only the exact first quality job can be reviewed.

A separate trusted deployment wrapper would have to pin its entire closure
before import and pass the independently reviewed detached pins and already
opened additive namespace descriptor. The issuer checks root UID, namespace
inode/device, ownership, directory mode and ACLs, obtains the independently
pinned publisher lock, uses no-follow descriptor-relative reads, verifies
immutable owner-controlled approval/policy/preflight and all source hashes
(including issuer identity and the separately pinned launcher), then requires
an independent fresh recheck of preflight, old spent marker, custody and
manager-lock identity. The wrapper must independently verify those
observations and preserve normal operational locking. A prior activation,
an inert preflight, or a synthetically valid packet is not authority.

The only write, once externally gated, is an owner-only, O_EXCL/fsynced
escrow record in the independently bound new namespace. It is read back
but is **not** a sealed selector, launch grant, or claim. Never infer
production qualification from a successful escrow write. The distinct
launch action requires its own external root-owned one-job approval, gate
integrity and fresh independent readback, verified same-worker lock
ownership, durable no-retry claim, and terminal runner/custody proof.

The non-root tests exercise detached parsing, existing-file refusal,
symlink and mode denial, import pin drift, old-generation refusal and
real scratch file persistence. They do not execute the protected root
adapter, prove immutable production observations or install anything.
The separate offline launcher fixture covers real two-process locks and
receipt failure/replay, not production job assignment.

```sh
python3 -B -m unittest tests.test_core_successor_issuer
python3 -O -B -m unittest tests.test_core_successor_issuer
```
