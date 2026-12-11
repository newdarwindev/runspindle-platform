# E4 private activation handoff

The code package is a separate immutable, transitive source closure readable
by the reduced UID; never relax the new root-private approval, escrow or
claim paths. Build the approval digest after the escrow and package manifest;
derive the request digest from that launch approval; seal the final private
activation outside the approved code manifest. This order has no digest cycle.

The root wrapper reads that root-private record using detached pins and
read-only immutable verification, then sends only the scoped packet on a
separate inherited sealed memfd to the same reduced worker launched over
the existing root-authenticated Unix channel. The child requires the real
root parent through SO_PEERCRED, a distinct root-owned anonymous fd with all
four seals, bounded canonical bytes, exact request digest and independent
attachment digest. Never accept activation via pathname/argv, mutable stdin
or an ordinary file. It does not issue approval or spend a claim.

Before any protected install/release, qualify the actual entry and package
complete import closure: entrypoint, interpreter, source manifest, complete
tools and runner_fleet import closure, current protected V1 fleet package
and archive wire/checker built into the established worker, exact route,
worker/helper/State, and ABI closure (frozen pure witness, exact old State,
new provider). A four-leaf startup pin is not the whole closure. The fixed
entry must only observe current guarded scope before invoking this handoff;
closed typed worker remains first quality only at 7 GiB and 1500 seconds,
and must obtain the existing genuine shared-custody/exclusive-manager claim.
No registration, publication of activation, dispatch or live worker occurs
from this module.
