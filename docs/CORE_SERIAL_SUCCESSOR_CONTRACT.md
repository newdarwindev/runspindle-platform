# Serial successor release contract (model only)

The bounded one-job canary supervisor is not a reusable dispatcher. Its
issuer namespace, installed closure, inactive review, and one-use marker
belong to one generation. A successful post-canary review does not
authorize a new generation or job. This change implements an in-memory
simulation with no runner APIs, filesystem access, subprocesses, authority
adapter, or production installer.

## Required before a real version can be released

1. **Additive generation and exact artifact review.** Independently seal a
   distinct generation, exact repository/workflow/run/attempt/head and
   immutable image, exact ordered cohort, approved roster/source files and
   manager/custody lock identities. Leave all prior selectors, receipts, and
   spent records immutable. The existing canary's publisher is bound to its
   own generation, so review the next issuer and versioned custody writer
   separately. An ordinary user process cannot turn a fixture packet into
   approval.
2. **Verify at each admission.** Confirm complete GitHub attempt/roster,
   in-scope unassigned selected job and exact prior prefix with independent
   teardown. Begin at the single reviewed quality job. Recheck current
   host idle/capacity and reactor inputs. Continue to use the existing
   pinned worker and double image-policy observation. Keep one worker,
   7 GiB cgroup limit, 25 minute lifetime and existing validation/isolation,
   hardware profile, disk, and admission gates unchanged.
3. **Lock before spending one claim.** The same reduced-privilege worker
   must hold the exact custody and manager locks and prove the kernel peer
   and lock identities through the protected supervisor channel. Bind
   each request/ACK to its generation, sealed release plan, exact source
   and exact job. Use a durable no-replace, fsynced record keyed by exact
   run/attempt/head/job with portable readback. Check all prior generations
   for that identity while serialized. Before lock proof nothing should be
   spent; once a claim is durable, timeout, process death or missing ACK
   must not permit another attempt. Do not reset the canary or earlier
   excluded job. The existing canary lock-first helper is a primitive, not
   an authorization protocol for a different request.
4. **Stop and reconcile after each job.** Require the assigned runner ID
   and exact job to match independent terminal success and host ledger,
   guest shutdown, owned payload disposal, registration removal, and
   independently read root-sealed custody proof. Stop on drift, OOM,
   failure, cancellation, uncertainty, or missing proof. An independent
   fresh observation may recommend only the next job in the reviewed
   serial prefix; an excluded job remains excluded. Job dispatch and
   protected installation are separate from this source contract.

## Synthetic checks

```sh
python3 -B -m unittest tests.test_core_serial_successor_model
python3 -O -B -m unittest tests.test_core_serial_successor_model
```

The model deliberately cannot establish actual release authority, kernel
lock ownership, marker persistence, guest or runner state, or eligibility
for production. Those require separate packaged integration/fault tests and
protected verification, then exact authorized live qualification.
