# Standalone exact E4 launch startup

This executable is separate from the existing protected readiness and
issue-only entries. Prospective code path:
`/opt/runspindle-fleet/core-successor-epoch4-code/launch-startup/launch_once.py`
with evidence-only `context.json` alongside it. Root-owned 0555 directory,
0444 immutable reviewed code and 0400 immutable canonical context; neither
creates or contains any authorization. The staged worker, controller,
readiness startup, launch bundle and issue-preview package are never changed.

The private context binds only the already measured root readiness source,
issue operator source and issue preview context SHAs. The startup rechecks
its own and those independently pinned immutable source bytes; it calls the
issue operator's source-bootstrap routine only (not preview, issue, or main)
to verify the exact 97+2+1 declared worker/controller/launch source files
before allowing either agent module into the process. `inspect-closures`
does not open the private authorization directory at all.

```sh
env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -S -B \
  /opt/runspindle-fleet/core-successor-epoch4-code/launch-startup/launch_once.py \
  inspect-closures CONTEXT_SHA256 SOURCE_SHA256
```

The separate action path additionally requires `launch-quality CONTEXT_SHA256
SOURCE_SHA256 INVOCATION_SHA256`. The invocation can only be an independently
approved root-owned immutable record, not one derived from inspection, preview,
issue escrow, or a changed scope. It binds exact first quality, authority and
code inode identities, separate action-time launch-approval SHA, sealed escrow,
independent E4 writer/record/selector/activation, exact historical v1/E3 binding,
inspector digest and stop/rollback evidence.

After reading that authority, it independently verifies the reduced identity,
root-controlled native tool bytes, fixed lock identities and one physical
worker. It binds the genuine controller's native read-only observer functions
and archive checker, then invokes the existing root launch bundle. That bundle
rechecks the independently sealed object chain before launch and before the
single durable claim; the native observers sample current GitHub and capacity
immediately, so the person's stable exact approval need not arrive during a
30-second observation. Any fresh evidence that changes job, image, cohort,
scope or limits invalidates the action. The root startup never acquires the
operational manager lock, publishes an issue, mutates E3, repeats a claim,
or advances to another job.

None of this source or tests creates a real launch invocation, approval,
selector, activation, escrow, GitHub dispatch or production registration.
The protected best-effort worker remains one exact job at 7 GiB/25 minutes,
and post-exit success still requires independently verified teardown.
