# Normal-route serial Core rehearsal

The fixture is not a launcher, deployment recipe, or new claim. It expects a
throwaway private ext4 chroot whose root inode is recorded in
`/work/.offline-core-serial-fixture` as `device:inode`, and private network
and PID namespaces. The only host filesystem exposed to the test should be a
read-only runtime such as `/usr` plus the private `/proc`. Do not bind any host
fleet directory, credential, QEMU device, service bus, or ledger into it.

Supply these as copies only:

- Current worker branch tools in `/work/tools`, the exact pre-existing legacy
  dispatcher bytes at the legacy path within the chroot, and the archived
  sealed-wire source at the required fixture location.
- Legacy installed fleet implementation (ca221100...) in scratch `/opt`.
  The reviewed support source (5134564...) supplies the issuer, coexistence,
  and v2 State and validators; do not overwrite legacy State.
- `/work/normal-fixture.json` with an exact frozen Core run/jobs readback,
  exact-head tracked image policy object and verified image manifest.
- `/work/exact-claim.json` as a local read-only copy of the existing one-shot
  claim. It is only read to verify scope; never delete or replace the original.
- An empty chroot ledger directory and local service identity standard
  (UID/GID 1000, supplementary runspindle-fleet group). Never use a host
  process' service credentials.

The test expects one auto-selected mutation_4 job, a physical sealed fixture
image and v1 receipt, both actual startup namespaces, two live-code image
policy checks against frozen inputs, one real SQLite reservation, negative
controls on the spent job and wrong scope, and exact synthetic serial
retention readback before a released/destroyed row. No guest is started and
all API observations are frozen; a success is not CI pickup.

A production successor still needs a separately reviewed root-owned versioned
epoch location and a serial watcher binding. The existing fixed epoch cannot
be overwritten or reused, the consumed review-2 claim remains permanent,
and routine unrelated routes retain their original coordinator unchanged.
