# Private read-only Core serial preflight

The compiler combines independently pinned policy with independently gathered
read-only inputs. It runs no observer itself: the caller supplies exact
GitHub attempt/roster and workflow bytes, protected ledger and root-sealed
archive readbacks, spent-markers, actual installed worker/helper/custody
inputs, and current precise storage, guest, lock and capacity observations.
The authorized host and GitHub observers stay separate from this source.
Each live observation has a short freshness bound; the protected worker
must re-observe at action time.

A detached policy digest is supplied from the independently reviewed
operator packet, not derived from the observations. It pins a new launcher
and issuer, old hashes to prevent replay, exact job scope, source hashes,
storage identity and conservative floors. It refuses a missing candidate
file, exact-head/workflow drift, active or uncertain custody, weakened guards,
unavailable original archive proof, and any existing successor stage. The
only accepted initial state is original canary success with verified
teardown, full exact unassigned successor cohort and original deferred job
still excluded. An unresolved deferred job never permits a full-run green
claim.

Treat returned bytes as a **private review artifact**, not a selector,
release, approval, or authority input. It has no state-changing adapter or
CLI that writes a file. Do not place private observations, raw payloads,
marker values, job IDs, or receipts in source control. Protected
installation and launch still require a separately reviewed exact successor
issuer, versioned closed source inputs, authenticated job-bound dual-lock and
no-replace claims, action-time approval and independent post-run receipts.
The compiler does not assess operator authority or independently attest the
integrity of observer transports.

```sh
python3 -B -m unittest tests.test_core_serial_preflight
python3 -O -B -m unittest tests.test_core_serial_preflight
```

All committed test inputs are synthetic.
