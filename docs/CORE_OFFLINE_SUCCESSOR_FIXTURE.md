# Offline serial-successor launcher qualification

Run the restricted launcher entrypoint as an ordinary user on Linux with
`/proc/locks` available:

```sh
python3 -I -B tools/offline_core_successor_fixture.py --self-test
python3 -B -m unittest tests.test_offline_core_successor_fixture
python3 -O -B -m unittest tests.test_offline_core_successor_fixture
```

The launcher creates and removes its own mode-0700 fixture directory. It
accepts no real route, job, credentials, guest, API, or production path.
It refuses to run as root. Its account, order, scope, generation, and
approval values are synthetic; a passing run grants no authority.

The two processes use the existing E3 kernel credential/FLOCK mechanism.
The child holds real custody and manager FLOCKs in the same process, sends
the exact fixture job/generation/scope digest, then waits for an authenticated
acknowledgment. The supervisor independently verifies that same peer owns
both recorded inodes before it writes and rereads an O_EXCL/fsynced per-job
claim. The claim name is invariant across generations for the exact fixture
attempt. Fixtures verify retention on exit after ACK and absence of a new
claim when a lock, scope, earlier approval, or pre-ACK worker is absent.
Then the supervisor independently reads terminal, assignment, disposal,
sealed serial checksum, and lock release evidence before continuing.
The terminal/runner/archive fixtures are synthetic even though their file
boundaries, locks and process transitions are real. Any failure stops
without fallback or erasure.

This is not the production adapter. Production still needs an independently
reviewed additive issuer/activation and exact installed identities, the actual
custody lock and immutable ledger/publisher implementations, separately
authorized kernel-channel admission for one exact job, independently observed
GitHub and privileged custody readback, and action-time qualification.
