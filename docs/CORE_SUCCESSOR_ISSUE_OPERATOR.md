# Bounded Core E4 issue-only operator

Proposed new protected evidence/source package:
`/opt/runspindle-fleet/core-successor-epoch4-code/issue/issue_once.py`
(root:root 0444 immutable) and adjacent canonical `preview-context.json`
(root:root 0400 immutable), in a separately approved 0555 immutable
directory. Worker, controller, readiness startup and launch bundle do not
change. The root operator must independently pin this code and context
before interpreter startup, and the code rechecks both.

Exact commands, after separate protected staging:

```sh
env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -S -B \
  /opt/runspindle-fleet/core-successor-epoch4-code/issue/issue_once.py \
  preview CONTEXT_SHA256 OPERATOR_SHA256
```

The same entry with `issue CONTEXT_SHA256 OPERATOR_SHA256 INVOCATION_SHA256`
is not a preview. It requires independently sealed exact issue-only
approval and invocation bytes and an already prepared dedicated private
namespace. No command, preview, proposed bytes, or hash is permission.

The preview context is canonical JSON plus LF, version 1. It carries the
worker, controller and launch manifest hashes; readiness config and
source hashes; the native interpreter hash; exact older E3 supervisor and
custody issuer source hashes; the E3 consumed marker hash; and exact
staged launch bundle source hash. The operator verifies all closed trees,
executes only the exact existing staged native readiness inspector, and
independently re-observes complete current read-only GitHub queue plus both
historical successes. It emits canonical policy and preflight data plus
their hashes and a **required approval hash, not an approval**. The
active read-only result must be at most 60 seconds old and the GitHub
snapshot at most 30 seconds old, measured from the start of those
observations. Identical captured facts produce identical expected hashes.

The exact approval scope is one issue-only escrow for the current
specific first `validation / quality` job and emitted policy/preflight
hashes. No job assignment, launch, selector publication, worker
activation, runner registration, fallback or retry. Record the person's
separate action-time approval and preserve its exact receipt outside this
source. Never represent the preview as approval. If an input expires,
discard it without issuance and obtain fresh exact authorization.

For a real authorization, the private source directory contains only
independently reviewed copies of the six staged roles. The descriptor-
checked source issuer executes from the exact private `source/issuer.py`
inode, never its same-byte worker copy. The issuer checks exclusively
created escrow under the existing private publisher lock. The operator
rechecks the exact approved bytes, fresh observation within both clocks,
the historical E3 marker and original lock identities before issuance.
It refuses pre-existing launch approval, activation, selector or the
same reviewed escrow and never retries. After genuine issue, separately
verify and seal the exact new escrow immutable. If seal or readback is
uncertain, preserve it; never repeat the issue. Independently authorize
later selector, activation and launch in their own review.

This repo contribution does not install the code, produce a genuine
approval/invocation, create a private issuer site or escrow, publish a
selector, or trigger CI.
