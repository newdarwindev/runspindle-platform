# Retain the exact Strix guest image pins

A guest overlay, a Docker cache entry, and a sealed runner base image are
different things. Never delete a sealed base while an installed route or a
retained overlay still references it. The runner image store should be on the
persistent fleet volume; keep verified compressed recovery copies separate from
guest scratch and CI caches. Do not rely on an Actions artifact with an expiry
as the only source for a pin.

Before capacity cleanup, use the complete active manifest set read from the
installed dispatcher's reviewed deployment, not a Git checkout's assumed
defaults. Run under the existing fleet maintenance lock at a verified idle
point. Independently reconcile the retained overlay backing chains; the checker
does not discover unlisted overlays or prove that an unlisted image is unused.

```sh
python3 -B tools/check_sealed_image_retention.py --store "$IMAGE_STORE" \
  --pin "$ORDINARY_ROUTE_MANIFEST" --pin "$VALIDATION_ROUTE_MANIFEST" \
  --reclaim-target "$PROPOSED_TARGET"
```

Add a `--pin` for every additional active candidate in that store. Do not proceed if the manifest inventory is incomplete. The checker blocks
unreadable images, hash mismatches and reclaim targets containing a protected pin. The checker itself never deletes, fetches, installs or modifies files.
It rejects symlinks and writable images even when their bytes match.

For owner-approved recovery, verify the archive checksum, enough space on the
fleet volume and in the backing pool, the decompressed SHA-256, and the QCOW2
format and backing-chain requirements. Stage on the same filesystem in a
private temporary file. Install atomically without overwriting a valid existing
image; preserve the store's established read-only ownership/mode and recheck
installed bytes. Keep the recovery archive. This is disk-state recovery only:
it does not authorize activating a runner, changing an allowlist, bypassing a
gate or starting a workload. If the exact bytes cannot be recovered, an
image reconstructed from inputs gets a new reviewed manifest and qualification;
never relabel it as the old digest.

For a pinned image with backing files, include a `backing_images` object in its
manifest mapping every backing file's absolute path to its SHA-256. Every file
must be sealed, local, and directly inside the selected image store. The checker
walks at most 32 qcow2/raw layers, rejects cycles, unused/missing backing pins,
unsafe paths, unsupported formats, external data files, metadata failures and
changes during inspection. QEMU is called with an explicit local file driver,
the already-checked read-only file descriptor, and backing traversal disabled;
each backing path is checked before it is opened.
File mounts at backing paths are rejected because the manifest cannot name
their hidden source files. The backing paths are checked again after chain
inspection so a newly mounted source cannot pass.
The reclaim collision check includes every discovered backing file and its
aliases/ancestors. A missing QEMU executable blocks verification.

If an active image path is a file bind mount, its active manifest must also
declare `bind_source_path` as the absolute source file path. The checker reads
this process's mount inventory and requires a read-only mount, a sealed local
source, and the same inode at the source and candidate paths. It blocks an
undeclared mount, a declared source without a matching read-only mount, or
multiple mounts stacked at the image path. A stacked path can hide a source
that the manifest cannot name or protect from reclaim, even when every mount
entry is read-only.
It checks the mount inventory, source-to-image inode identity, and source
metadata again after chain inspection so a late mount or source replacement
cannot pass. The source file and its ancestors are
protected from reclaim. Updating an
installed manifest or adding a bind mount requires separate approval; this
source change does neither.

This remains a read-only preflight, not a cleanup installation or authorization.
Run it under the existing maintenance lock with the complete active image and
retained-overlay inventory. Recovery archives must remain in durable storage
outside scratch/cache; this checker does not approve their deletion.
