from dataclasses import replace
from unittest import TestCase

from tools import core_successor_stable_issue_binding as b
from tests import test_core_successor_issue_operator as fixtures


class StableIssueBridgeTests(TestCase):
    def setUp(self):
        self.f=fixtures.BoundedIssueOperator()
        self.f.setUp()
        p=self.f.preview()
        self.receipt={"version":1,"kind":"authenticated-owner-exact-core-e4-stable-scope",
                    "approved_action":"issue-one-escrow-only","auth_event_sha256":"9"*64,
                    "context_sha256":self.f.ctx,"stable_policy_sha256":p["policy_sha256"],"job_id":800,
                    "owner_approved_at_unix":1000,"expires_at_unix":1600,"max_escrows":1,"launch_allowed":False}
        self.pins=b.VerifiedExternalReceiptPins(b.op.hash_bytes(b.op.canonical(self.receipt)),
                   "9"*64,p["policy_sha256"],self.f.ctx,800)

    def fresh(self,now):
        return self.f.preview(now=now,github_at=now-4,native=self.f.native|{"read_at_unix":now-6})

    def check(self,now=1120,p=None,record=None,pins=None):
        return b.bind_fresh_issue_wire(self.pins if pins is None else pins,
             b.op.canonical(self.receipt if record is None else record),self.fresh(now) if p is None else p,now)

    def test_single_stable_scope_remains_exact_for_new_fresh_observation(self):
        a=self.check()
        c=self.check(now=1170)
        self.assertEqual(a["stable_owner_receipt_sha256"],c["stable_owner_receipt_sha256"])
        self.assertEqual(a["policy_bytes"],c["policy_bytes"])
        self.assertNotEqual(a["wire_approval_sha256"],c["wire_approval_sha256"])
        self.assertFalse(a["execution_authority"]); self.assertFalse(a["issue_executed"])
        self.assertEqual(a["must_expire_at_unix"],1146)
        import json
        self.assertEqual(json.loads(a["issuer_wire_bytes"])["kind"],"external-core-successor-issue-only")

    def test_missing_tampered_stale_or_wider_owner_event_refused_even_if_rehashed(self):
        with self.assertRaises(b.BridgeRefused):self.check(pins=replace(self.pins,original_authenticated_action_sha256="1"*64))
        for patch in ({"launch_allowed":True},{"max_escrows":2},{"job_id":801},
                      {"expires_at_unix":1901},{"approved_action":"launch"}):
            r=self.receipt|patch
            with self.assertRaises(b.BridgeRefused):
                self.check(record=r,pins=replace(self.pins,owner_receipt_sha256=b.op.hash_bytes(b.op.canonical(r))))
        with self.assertRaises(b.BridgeRefused):self.check(now=1601)

    def test_stale_preview_predating_owner_action_or_changed_policy_never_binds(self):
        with self.assertRaises(ValueError):self.check(p=self.f.preview())
        with self.assertRaises(ValueError):self.check(p=self.fresh(1120),now=1151)
        p=self.fresh(1120)
        wrong=p["policy"]|{"job_id":801}
        with self.assertRaises(b.BridgeRefused):
            self.check(p=p|{"policy":wrong,"policy_sha256":b.op.hash_bytes(b.op.canonical(wrong))})
        with self.assertRaises(b.BridgeRefused):self.check(p=p|{"expires_at_unix":2000})
