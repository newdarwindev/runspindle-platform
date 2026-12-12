"""Offline Ed25519 fixtures. Keys exist only in the test process."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import test_core_retry_v2 as baseline
from tools.core_custody_epoch4 import core_retry_signatures_v2 as sig
from tools.core_custody_epoch4 import core_retry_v2 as v
from tools.core_custody_epoch4.core_retry_evidence import EvidenceRejected, ROOTS, canonical
from tools.serial_review import release_v2 as release


class Signatures(unittest.TestCase):
    def setUp(self):
        self.f = baseline.Cases()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def empty(self):
        for table in ("resources", "control", "events"):
            self.assertEqual(0, self.f.state.db.execute("SELECT count(*) FROM " + table).fetchone()[0])
        self.assertFalse(self.f.manager or self.f.backend.held or self.f.state.db.in_transaction)

    def sign_invalid(self, role, raw):
        # A real signature over deliberately incorrect input exercises the verifier
        # independently of issuer-side policy. There is no such public issuer API.
        pin = self.f.pins[role]
        header = dict(version=2, algorithm="Ed25519", purpose=role, signer=pin.signer,
                      fingerprint=pin.fingerprint, expires_unix=900,
                      payload_sha256=sha256(raw).hexdigest())
        data = b"strix/ordinary/v2/" + role.encode() + b"\0" + canonical(header) + b"\0" + raw
        return canonical(header | {"signature": self.f.keys[role].sign(data).hex()})

    def test_canonical_grant_and_boundaries(self):
        f = self.f
        malformed = [None, b"", b" "*16385, b"[]", b"\xff", b"["*2000+b"]"*2000,
                     b'{"a":NaN}', b'{"a":Infinity}', b'{"b":1,"a":2}', f.raw + b"\n",
                     f.raw.replace(b'"attempt":2', b'"attempt":2,"attempt":2'),
                     canonical(f.doc | {"unknown": 1}),
                     canonical(f.doc | {"scope": f.scope | {"job_id": 1000}})]
        for raw in malformed:
            with self.subTest(size=len(raw or b"")), self.assertRaises(EvidenceRejected):
                sig.issue_grant(f.pins[sig.GRANT], f.keys[sig.GRANT].sign, raw, f.release,
                                f.pins[sig.RELEASE], f.release_signature, f.clock)

    def test_even_signed_identity_drift_is_rejected_by_worker(self):
        f = self.f
        for field in v.FIXED:
            with self.subTest(field=field):
                f.raw = canonical(f.doc | {"scope": f.scope | {field: None}})
                f.grant_signature = self.sign_invalid(sig.GRANT, f.raw)
                f.reg = replace(f.reg, grant=release.sha(f.raw))
                with self.assertRaises(EvidenceRejected):
                    f.dispatch()
        self.assertFalse(f.reads)
        self.empty()

    def test_envelope_closed_schema_and_size(self):
        f = self.f
        original = f.grant_signature
        for bad in (None, True, b"", b"x"*1025, original+b" ",
                    original.replace(b'"version":2', b'"version":2,"version":2'),
                    *(canonical(json.loads(original) | change) for change in
                      [dict(version=True), dict(unexpected=True), dict(algorithm="other"),
                       dict(signature="a"*126), dict(signature="F"*128),
                       dict(expires_unix=True), dict(signer="other"), dict(purpose=sig.JOB)])):
            f.grant_signature = bad
            with self.assertRaises(EvidenceRejected):
                f.dispatch()
        self.empty()

    def test_all_domains_reject_wrong_role_and_forgery(self):
        f = self.f
        f.issue()
        values = {sig.RELEASE: f.release_signature, sig.GRANT: f.grant_signature,
                  sig.JOB: f.jobs["quality"]}
        original = f.reg.worker.read_signature
        for role, raw in values.items():
            forged = canonical(json.loads(raw) | {"signature": "0"*128})
            for bad in [forged, None] + [value for key, value in values.items() if key != role]:
                def read(which, name):
                    return bad if which == role else original(which, name)
                f.reg = replace(f.reg, worker=replace(f.reg.worker, read_signature=read))
                with self.subTest(role=role), self.assertRaises(EvidenceRejected):
                    f.dispatch()
        self.empty()

    def test_rejected_key_policies_each_domain(self):
        f = self.f
        f.issue()
        for role, pin in list(f.pins.items()):
            for bad in (None, replace(pin, revoked=True), replace(pin, revoked=0),
                        replace(pin, signer="unknown"), replace(pin, public_key=b"x"*31),
                        replace(pin, fingerprint="0"*64), replace(pin, fingerprint="x"),
                        replace(pin, purpose="other")):
                with patch.dict(f.pins, {role: bad}), self.assertRaises(EvidenceRejected):
                    f.dispatch()
        self.empty()

    def test_dependency_mismatch_and_wrong_signer(self):
        f = self.f
        with patch.object(sig.cryptography, "__version__", "unreviewed"), self.assertRaises(EvidenceRejected):
            f.dispatch()
        for sign in (None, lambda _: True, f.keys[sig.JOB].sign):
            with self.assertRaises(EvidenceRejected):
                sig.issue_release(f.pins[sig.RELEASE], sign, f.release, 900, 500)
        self.empty()

    def test_expiry_and_release_chain(self):
        f = self.f
        for release_id, expires in ((f.release, 500), (f.release, 899), ("0"*64, 1000)):
            with self.assertRaises(EvidenceRejected):
                rs = sig.issue_release(f.pins[sig.RELEASE], f.keys[sig.RELEASE].sign,
                                       release_id, expires, 499)
                sig.issue_grant(f.pins[sig.GRANT], f.keys[sig.GRANT].sign, f.raw, f.release,
                                f.pins[sig.RELEASE], rs, 500)
        f.issue()
        f.clock = 900
        with self.assertRaises(EvidenceRejected):
            f.dispatch()
        self.empty()

    def test_wrong_signed_numeric_identity_label_or_parent(self):
        f = self.f
        f.issue()
        with f.reg.guard(f.state):
            view = f.source(None)._read(f.state, f.reg.grant, f.release)
        body = json.loads(dict(sig._jobs(view))["quality"])
        self.assertEqual(self.sign_invalid(sig.JOB, canonical(body)), f.jobs["quality"])
        for field, bad in (("attempt", 1), ("label", "other"), ("name", "validation / rust"),
                           ("job_id", 9000), ("job_id", True), ("release_sha256", "0"*64),
                           ("grant_sha256", "0"*64), ("unknown", 0)):
            f.jobs["quality"] = self.sign_invalid(sig.JOB, canonical(body | {field: bad}))
            with self.subTest(field=field), self.assertRaises(EvidenceRejected):
                f.dispatch()
        self.empty()

    def test_no_reissue_on_remap_before_first_claim(self):
        f = self.f
        f.issue()
        f.rows["rust"]["id"] = 9999
        with self.assertRaises(EvidenceRejected):
            f.issue()
        with self.assertRaises(EvidenceRejected):
            f.dispatch()
        self.empty()

    def test_unavailable_binding_store_cannot_mean_absence(self):
        f = self.f
        def unavailable():
            source = f.source(None)
            return replace(source, read_signature=lambda role, name: None if role == sig.JOB
                           else source.read_signature(role, name))
        issuer = replace(f.reg, worker=unavailable(), reservation=unavailable())
        signer = Mock(side_effect=f.keys[sig.JOB].sign)
        with self.assertRaises(EvidenceRejected):
            sig.issue_jobs(issuer, f.state, f.details, f.pins[sig.JOB], signer)
        signer.assert_not_called()
        self.empty()

    def test_detached_release_verification_and_idempotent_issuance(self):
        f = self.f
        self.assertEqual(1000, sig.verify_release(f.pins[sig.RELEASE], f.release,
                                                 f.release_signature, f.clock))
        with self.assertRaises(EvidenceRejected):
            sig.verify_release(f.pins[sig.RELEASE], "0"*64, f.release_signature, f.clock)
        f.issue()
        issuer = replace(f.reg, worker=f.source(None), reservation=f.source(None))
        signer = Mock(side_effect=f.keys[sig.JOB].sign)
        self.assertEqual({}, sig.issue_jobs(issuer, f.state, f.details, f.pins[sig.JOB], signer))
        signer.assert_not_called()
        self.empty()

    def test_issuer_refuses_disagreeing_readers_before_signing(self):
        f = self.f
        left, right = f.source(None), f.source(None)
        def drift(*args):
            got = right.get(*args)
            if got.get("jobs"):
                got["jobs"][-1]["id"] += 5
            return got
        signer = Mock(side_effect=f.keys[sig.JOB].sign)
        issuer = replace(f.reg, worker=left, reservation=replace(right, get=drift))
        with self.assertRaises(EvidenceRejected):
            sig.issue_jobs(issuer, f.state, f.details, f.pins[sig.JOB], signer)
        signer.assert_not_called()
        self.empty()

    def test_worker_and_state_must_have_separate_readers(self):
        f = self.f
        f.issue()
        reg = f.reg
        for field in ("read_pin", "read_signature"):
            f.reg = replace(reg, reservation=replace(reg.reservation, **{field: getattr(reg.worker, field)}))
            with self.assertRaises(EvidenceRejected):
                f.dispatch()
        self.empty()

    def test_late_revocation_rolls_back_all_rows(self):
        f = self.f
        f.issue()
        source = f.reg.reservation
        def policy(role):
            pin = f.pins[role]
            if role == sig.JOB and f.state.get(v.ATTEMPT):
                return replace(pin, revoked=True)
            return pin
        f.reg = replace(f.reg, reservation=replace(source, read_pin=policy))
        with self.assertRaisesRegex(EvidenceRejected, "revoked"):
            f.dispatch()
        self.empty()

    def test_cancellation_after_claim_before_allocation(self):
        f = self.f
        f.issue()
        source = f.reg.reservation
        def get(*args):
            row = source.get(*args)
            if f.state.get(v.ATTEMPT) and "jobs" not in row:
                row.update(status="completed", conclusion="cancelled")
            return row
        f.reg = replace(f.reg, reservation=replace(source, get=get))
        with self.assertRaisesRegex(EvidenceRejected, "fresh run"):
            f.dispatch()
        self.empty()

    def test_cancelled_job_and_failed_teardown_stop_issuer(self):
        f = self.f
        f.finish("quality")
        claim = f.state.get(v.ATTEMPT + ":claim:quality")
        with patch.dict(f.rows["quality"], conclusion="cancelled"), self.assertRaises(EvidenceRejected):
            f.issue()
        f.removed = False
        with self.assertRaises(EvidenceRejected):
            f.issue()
        self.assertEqual(claim, f.state.get(v.ATTEMPT + ":claim:quality"))
        self.assertFalse(f.state.active())

    def test_phase_signatures_wait_for_verified_prerequisites(self):
        f = self.f
        f.add("mutation_2")
        f.rows["mutation_2"]["status"] = "waiting"
        f.add("strix-linux-x64")
        f.rows["strix-linux-x64"]["status"] = "waiting"
        f.issue()
        self.assertEqual(set(ROOTS), set(f.jobs))
        f.blocked = {f.rows[k]["id"] for k in ROOTS if not k.startswith("auth")}
        for i in range(1, 6):
            f.finish(f"auth_{i}")
        f.rows["mutation_2"]["status"] = "queued"
        with self.assertRaises(EvidenceRejected):
            f.dispatch("mutation_2")
        f.finish("mutation_2")
        self.assertEqual(set(ROOTS) | {"mutation_2"}, set(f.jobs))
        f.blocked.clear()
        for name in ROOTS:
            if not name.startswith("auth"):
                f.finish(name)
        f.rows["strix-linux-x64"]["status"] = "queued"
        final = f.finish("strix-linux-x64")
        self.assertEqual(set(v.GRAPH), set(f.jobs))
        claim = final["details"]["ordinary_core_retry_v2"]
        self.assertEqual(release.sha(f.jobs["strix-linux-x64"]), claim["signature_sha256"])

    def test_missing_committed_signature_is_not_recreated(self):
        f = self.f
        f.finish("quality")
        del f.jobs["rust"]
        with self.assertRaisesRegex(EvidenceRejected, "disappeared"):
            f.issue()
        with self.assertRaises(EvidenceRejected):
            f.dispatch("component")
        self.assertIsNone(f.state.get(v.ATTEMPT + ":claim:component"))

    def test_checkout_support_import_evidence(self):
        worker = release.read(release.WORKER).decode()
        self.assertIn("from runner_fleet.state import State\n    if mixed:\n"
                      "        from tools.runner_fleet.state import State", worker)
        for role, expected, state in (
            ("rollback", "8e6a757fe0ad855e07d4cd33e9e346bcc20bbfaa85d147cab94dcf3cb9a57efe",
             "a92832f4eb57be8dc224c272106efd1c613d66aa2c2066e2b9df65f436b83bdf"),
            ("candidate", "4ef758a4b29765178f91994b82f224c53ecb3e422ab04c5524f69b35072d5546",
             "782421a044d39cb03a09d88400ded1c71cfecdd919e5e2a04179aa8f704faba8"),
        ):
            data = release.read("docs/core-serial-review/" + role + ".json")
            self.assertEqual(expected, release.sha(data))
            manifest = json.loads(data)
            self.assertEqual(baseline.pilot.SUPPORT_SHA, manifest["sources"]["support"])
            self.assertEqual(state, manifest["leaves"]["support/" + release.STATE])
            self.assertNotEqual(state, json.loads(baseline.INVENTORY)["leaves"][release.STATE])


if __name__ == "__main__":
    unittest.main()
