# Strix runner capacity

The foreground service described in [serial validation](STRIX_SERIAL_SERVICE.md)
also supports an explicitly selected pool release. A source checkout cannot
activate slots. The operator must qualify all 13 Core jobs in serial order,
including the final Actions check, protect the ledger receipt and approve a
new signed release under exclusive custody.

## Handoff

Drain the existing coordinator. Verify the absence of live registrations,
guests, cgroups, payloads and unresolved reservations. Compare each physical
owner with the latest corresponding ledger events and independent stop
evidence. Missing historical generations require a fresh authorized decision.
Preserve the exact prior selector, source, user unit, network unit, writer
closure and restore evidence. Never rewrite earlier receipts or shared images.

Version 3 binds the serial qualification digest, the core image and manifest,
the original generation receipts, both source measurements, the independent
verifiers, the host helper, network inputs and explicit capacity policy. The
worker and the transaction independently verify the transition under the
original custody lock. The native schema, transaction, image reference and
archive disposal rules still apply. The pool has its own bounded reservation
method for an explicit slot. Mixed legacy enablement flags remain off.

Use `--staged-inspect` to compare the inactive release with live Core
results and the original reservation and teardown evidence. Apply the
network only offline through the existing system network unit. Its
`pool_network.py` entry point takes exclusive custody and refuses an occupied
slot. The dispatcher only verifies that topology. The selected `--check`
requires all the dedicated interfaces, service accounts, proxies and canaries.
Keep the original service startup checks, build mount and restart policy.
No network or image change is allowed from a worker.

## Load trials

1. Start with two independent eligible Tether jobs after the exact Core proof.
   The Tether aggregate still depends on both results. Only the signed Tether
   head is eligible until its required check and teardown are complete.
2. Prefer eligible jobs that fit the next trial within the same dependency and
   auto-merge tier. Preserve the oldest ready job when a group must shrink.
   Auxiliary routes remain single guest. Each reservation has a distinct
   generation, resource, slot, runner name, job identity and dedicated label.
3. Serialize reservation through observed startup. Account for the other
   guests by their actual PID, service invocation and owner. Serialize runner
   registration per repository. Each listener rechecks its own job and
   current PR after the bounded wait for peers. A failed peer cannot authorize
   a dependent job or qualify a trial.
4. Compare the Actions execution intervals and independently observed VM
   lifetimes. Require positive simultaneous overlap, successful results,
   distinct assignments, measured peaks below limits, verified archive
   custody, registration removal, empty slots and released references.
   Commit a receipt for that release and width in the native control table.
   Increase the limit one slot at a time, up to four. No qualification is
   inferred from capacity, boot, queue size or a green unrelated check.

Size by the exact repository, workflow blob and job. Unrecognized profiles
use the full 7 GiB allowance. Only light and slim jobs may use slot 3. Charge
all planned memory limits, crediting only resident anonymous bytes already
accounted for in available RAM. The fleet limit is 21 GiB and the host reserve
is 2 GiB. Defer on memory or I/O pressure. Budget every full overlay plus
overhead, a shared 24 GiB disk reserve and the 30 GiB root floor. Check the
mounted filesystem and underlying thin pool separately at each reservation.

## Recovery and evidence

Read `inventory`, `queue_change`, `pr_changed`, `wave`, `pickup`, `released`
and `trial_passed` events with their workflow IDs. Reconcile terminal jobs
against live GitHub Actions, the durable control entries, sealed VM receipts
and the archive verifier. Rejected or deferred work must leave other eligible
work discoverable. A lost registration cleanup response requires an exact
matching terminal assignment and proven guest disposal. Uncertain physical
state stays occupied.

For rollback, drain again and reverify all owners under exclusive custody.
Restore the verified previous network and selector only when their owner
decisions still apply. If the trial changed an owner the prior release held,
issue a fresh signed reconciliation for the rollback source. Keep the newer
records, previous activations and all protected logs intact.

Run `tests/test_strix_pool.py` and `tests/test_strix_pool_claims.py`
alongside the serial, queue, routing and image binding tests. A successful
test suite alone cannot promote a slot.
