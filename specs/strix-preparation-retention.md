# Strix image preparation: low-space retention

Only the stopped auxiliary guest for Platform image preparation (fleet job
`-2`) can omit its redundant disk archive. The complete root-owned standalone
candidate, exact candidate and build-log hashes, candidate manifest, guest
serial diagnostics, private seed/key custody and the teardown ledger stay.
This does not change trace/log retention, alternate probes, normal job cleanup,
or image admission.

After successful publication, the builder rechecks capacity on the actual
fleet mount's backing device. It uses live thin-pool allocation counters, not
filesystem free space alone, and checks both pool and filesystem headroom.
The optional snapshot must fit above the ordinary four-slot 124 GiB reserve
(or a higher configured reserve), with the full preparation disk allowance
and the existing 8 GiB overhead margin. Equality permits normal retention.
Unknown or invalid capacity stops cleanup; it is neither retention permission
nor deletion permission. A partial or unsuccessful build keeps its guest.

When headroom is known and insufficient, the builder requires a standalone
candidate and an independent QEMU content comparison. The immutable archive
seal and evidence readback must succeed before the exact stopped overlay is
unlinked. Faults retain the overlay and do not produce a verified teardown.
No existing archives or image pins are affected. Qualification requires the
installed whole-build path to run successfully; synthetic tests do not
authorize deployment or prove live capacity.
