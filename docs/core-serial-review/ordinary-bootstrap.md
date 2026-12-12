# Ordinary stopped bootstrap preflight

DOT-STRIX-20261212T0947Z-BOOTSTRAP · Parent b3587df

1. From the review checkout in the authorized service owner's existing
   user-manager session run the following without privileges.

   ```sh
   python3 -IB tools/serial_review/bootstrap_inspect.py --inspect
   ```

   Require packet, observed and stopped true and exit zero. This compares
   two fixed systemctl --user show results including working directory,
   inactive/dead and both PIDs zero. No command lines, paths or PIDs are
   emitted. Exit 2 includes a running unit or unavailable bus. The review
   sandbox returned packet true and observed false. Never substitute
   system scope. The E4 publisher preview covers first-quality escrow only.
2. Independently authenticate the [installer](guarded-install.md), exact
   candidate imports and bootstrap source_digest
   `c52eeb706f4ca871e8e6d6a71f08c0a1fa789144af5074eca822ebed24873fb9`
   before import. The protected parent must already own durable inhibition
   of all writers and restarts and independent witness retention. Supply
   its synchronous authenticated snapshot callable. Each Snapshot binds
   the approval, private raw user-unit observation, measured unit definition,
   inhibition generation, positive inhibition, SHA-256 of independently
   retained latest native witness marker bytes, fresh same-boot BOOTTIME
   nanoseconds and trusted Unix seconds. Sample anew on every call within
   two seconds. Never derive retained evidence from the local selector.
3. In the verified single-threaded isolated -IB operator retain the live
   mount namespace FD and read-only original policy FD before entering
   the separately qualified private mount namespace. Present candidate
   policy on the original lock and independently resolve the selected
   service view. Supply projection as both support revisions mapped to
   complete archive leaf names plus writer-policy.json mapped to absolute
   canonical strings. Require private propagation and fresh inode checks.
4. Independently approve SHA-256 of canonical plan with LF. Use exact
   _scope fields, including source_digest, installer inventory, action,
   unit definition, fence, native domain, ledger and record, survey baseline,
   both policy hashes and canonical projection digest. slots hashes canonical
   ordered [signer,fingerprint] pairs for package, transition and installation.
   Use already enrolled native readers with trusted now and the installer
   Operator and separate signed ticket. No CLI selects providers.
5. Only after separate operation approval the protected parent calls
   tools.serial_review.ordinary_bootstrap.invoke(action, operator=operator,
   readers=readers, plan=plan, approved=approved, projection=projection,
   snapshot=snapshot, live_fd=live_fd, policy_fd=policy_fd).
   This is an apply boundary. Native receipt verification and custody then
   manager locking remain in the installer. Keep fenced on every return
   or exception and follow its independent reopen and rollback checklist.

**Stop** without the authenticated stopped-supervisor handoff above.
This adapter cannot grant that capability. No-apply never enters invoke.
Focused tests use python3 -B -m unittest tests.test_strix_bootstrap and -O.
