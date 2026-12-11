# E4 trusted root readiness bootstrap

This startup has **no launch, publisher, or registration mode**. It verifies
the staged worker (97 files) and separately reviewed controller (2 files)
before inserting either directory into isolated Python. Standard library
startup is the only import boundary before closure verification. The
controller's tools are resolved from its separate pinned namespace; the
worker loader remains at the original staged path. It does not look for
any E4 approval, escrow, selector, activation, or claim.

Proposed new paths:
- `/opt/runspindle-fleet/core-successor-epoch4-code/worker` and sibling
  `worker-manifest.json`: existing staged worker, no bytes changed.
- `/opt/runspindle-fleet/core-successor-epoch4-code/controller` and sibling
  `controller-manifest.json`: separately reviewed two-file controller.
- `/opt/runspindle-fleet/core-successor-epoch4-code/startup/root_readiness.py`
  and `startup/readiness.json`: distinct readonly startup and config.

A separately authorized installer must independently verify the exact
source digest, avoid overwriting any existing file, install a fresh
root-owned 0555 startup directory with root-owned 0444 startup code and
0400 config, seal both leaves and the directory immutable, then verify
owner, mode, inode and exact SHA-256. Each closed manifest is a root-owned
immutable 0444 sibling of the directories. No E4 private namespace is
created for readiness. The existing roots remain untouched.

The detached config is canonical JSON plus LF with version 1. It binds
`worker_manifest`, `controller_manifest`, `interpreter`, `gh`,
`archive_checker`, `image_sha256`, prior E1/E2/E3 `old_markers` (exact
SHA-256 in that order), and exact existing reduced `worker_uid`,
 `worker_gid`, and sole supplementary `worker_groups` match the existing
enrolled fleet identity. The `native_commands` map independently pins sudo,
findmnt, dmsetup, and lvs at the fixed native paths. Review pins come from former immutable
evidence and independently verified actual files, not from self-hashing a
present configuration to obtain authority. No config is minted by this
module. The installed worker-runtime file independently binds the existing
storage and custody+manager inode identities.

After independently validating the interpreter and startup trust seed,
the root operator may run one bounded authenticated inspection, with no
arbitrary environment injection:
```sh
env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
  /usr/bin/python3 -I -S -B /opt/runspindle-fleet/core-successor-epoch4-code/startup/root_readiness.py \
  inspect-closures CONFIG_SHA256 STARTUP_SHA256
```
Use `inspect-readiness` to additionally verify the exact still-unassigned
first quality job against the full current cohort, prior untouched
exclusion/attempt markers, the original assigned runner and independent
native sealed archive, current capacity and no guest, and the exact
read-only custody under existing shared lock. No manager lock or production
ledger write is taken. GitHub calls are GET-only through the existing
reduced enrolled account with controlled HOME/USER/PATH, locale, and
prompts off. Stdout only contains observation outcome and timestamps,
not credentials, marker bytes, or log contents. A report is not authority.

A different, separately reviewed protected writer procedure would later
need fresh exact issuer input, distinct no-replace sealed escrow, new E4
writer policy and selector, worker activation, and separate launch approval
under the existing lock and seal mechanisms. This source implements no
writer procedure, selector publication, live launch, or CI mutation.
