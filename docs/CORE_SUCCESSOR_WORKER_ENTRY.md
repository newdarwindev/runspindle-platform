# Core successor worker-side binding

This source adapter binds an exact first-quality request to the existing
worker's callback between the custody/manager State.lock() and any admission.
It has no CLI, installer, alternative GPU/VM path, or production execution from
unreviewed inputs. It uses the existing root-peer check, previously reviewed Core
identity/queue verification, and audited `worker.run` rather than copying or
replacing protected E3 code.

The wrapper must provide independently verified immutable launcher approval,
escrow and source pins. The adapter refuses old selector identity or an older
custody provider. It accepts one exact first job after canary success and no
other queue state; verifies the entire attempt roster and exact scoped runners;
and repeats job and concrete resource checks inside both actual worker locks
before asking for the root's per-job durable ACK. It does not take either lock
in advance, reset predecessor markers, or fall back to another job.

A separately packaged versioned E4 custody provider is still required. The E3
selector is only historical immutable image/worker provenance. The actual E3
custody gate names its own active namespace and constructs E3-scoped authority;
it cannot be supplied as the E4 live gate. A new provider must expose its own
reviewed generation and selector source, preserve the exact legacy image
attestation and v1 writer/custody semantics, and be independently qualified
with actual protected wrappers before any live action. The existing trusted
imports and system runtime closure must separately be proven at packaging.
No production credential, protected source or immutable live artifact is
changed by this candidate.

Tests use frozen/synthetic inputs, inspect the existing audited worker source's
callback ordering, and exercise a same-process fixture under real shared custody
and exclusive manager FLOCKs. They do not demonstrate a completed E4 package,
real authorization, GitHub assignment, or actual host teardown.

```sh
python3 -B -m unittest tests.test_core_successor_worker_entry
python3 -O -B -m unittest tests.test_core_successor_worker_entry
```
