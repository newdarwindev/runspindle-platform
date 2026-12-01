# Offline Strix evidence rehearsal

From the repository root:

```sh
python3 -m unittest discover -s tests -p 'test_strix_gate_rehearsal.py' -v
```

All revisions, runner labels, assignments and cleanup claims are invented JSON
records. The fixture closes its gate only for the exact revision, a completed
job assigned to the expected runner label, each named check passing, and
positive evidence for cleaning up the slot, process and registration.
The frozen cases also bind the repository, event, run, job, attempt, architecture
and image. An unassigned quota or capacity deferral keeps the fixture gate
unverified. Assigned cancellation reports cleanup independently and never credits
the job as passed. These cases extend the rehearsal from #78 and #79.
A denial can pass the rehearsal without passing that gate.

No tests read or modify Actions, runner services, live logs, credentials,
network, CI configuration or deployment. To clear the real blocker, verify
the current head/base and required checks from GitHub, actual runner
registration/label and assignment, available capacity, and independent
teardown evidence for the exact run.
