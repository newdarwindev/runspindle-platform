# Inert ordinary retry overlay

This is the source recipe and reference manifest for the independently
verified 14-file review overlay. The tar itself is not committed and is
not an installation or activation package.

Run `python3 -B tools/prepare_ordinary_retry_overlay.py BASE_TREE REVIEW_TREE NEW_TAR`.
Use separate, read-only checkouts of the two commits named in the manifest;
NEW_TAR must be a nonexistent file in a disposable directory. The recipe
checks the original deployed worker, State and backend hashes, the exact
output hash, byte-for-byte reproducibility and sealed memory-file readback.
It reads no host, ledger, signer or grant material. No protected state is
created. The published archive hash is
`e67e3c126f7a6cac8dc6ff8dcf254ba7eeb3cff273dfb3b5cd45e9f7a64f8a95`.

To repeat the offline tests, apply the overlay only to a disposable
copy of BASE_TREE, then run
`PYTHONPATH=.:tests python3 -B -m unittest test_core_retry_evidence test_core_retry_gate_v1 test_core_retry_observer_v1 test_core_retry_registration_v1 test_fleet_state`
and repeat under `-O`. Never unpack this tar into a service, enabled
checkout, or protected package directory.
