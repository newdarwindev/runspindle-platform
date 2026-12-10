# Qualifying a new dispatcher against an existing sealed image

A running service and an import-only check do not establish that its worker is
authorized to reserve a guest. Before a launcher change, run the read-only
`tools/strix_custody_preflight.py` on the target host with the exact reviewed
dispatcher path, dispatcher SHA-256, and image SHA-256. Run it as the existing
service identity, not as root. It uses the installed custody verifier and the
canonical ledger; it does not import the candidate, start a guest, change policy,
or submit CI. It verifies actual image bytes while holding the shared custody
lock. Repeat the admission check under the existing rollout locks before any
authorized activation. This preflight is one gate, not live acceptance.

## Durable change, not implemented by this preflight

V1 ties the exact dispatcher digest to a protected writer policy, and the
immutable image receipt in turn binds that policy. A policy-only edit invalidates
the receipt. The worker and reservation layer both require the exact published
namespace; adding an unrecognized sibling record does not authorize anything.

A transition needs a separately reviewed versioned custody design. Preserve
the original image, pinned manifest, writer policy, qualification receipt and
historical ledger boundary. The next version must bind the reviewed dispatcher
and verifier source, original receipt, image, manifest, writer set, and exact
custody lock, and enforce the same transition in worker and reservation logic.
Retain single-slot isolation until capacity is separately qualified. A partially
published transition must refuse admission while the prior verifier and evidence
remain available for rollback. Do not reinterpret the original receipt, weaken
the checks, or treat approval for code as approval to modify protected files.

Acceptance for that separate implementation: matching transition admitted by
both paths; incorrect dispatcher, writer, lock, receipt, manifest, image,
ledger boundary, or interrupted publication rejected; original evidence
byte-identical after rollback; separately authorized real automatic pickup,
required CI passing, independently verified runner, guest, and retention cleanup.
