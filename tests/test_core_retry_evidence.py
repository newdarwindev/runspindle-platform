import copy
from dataclasses import replace
import unittest
from tools.core_custody_epoch4.core_retry_evidence import (
    AUTH, PARTITIONS, ROOTS, EvidenceRejected, VerifiedScope,
    require_reservation_evidence, worker_evidence,
)


class RetryEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.scope = VerifiedScope(10, True, 20, 30, 2, 40, "ci/example",
                                   "a"*40, "b"*40, "c"*40, "a"*64, "b"*64, "c"*64,
                                   "d"*64, tuple(range(101, 114)), 700)
        self.ids = {name: i+201 for i, name in enumerate((*ROOTS, "mutation_2", "strix-linux-x64"))}
        rev = {"id": 10, "full_name": "newdarwindev/runspindle-core", "private": True}
        self.base = {"now_unix": 500, "workflow_blob": "b"*40, "partition_blob": "c"*40,
                     "run": {"id": 30, "run_attempt": 2, "workflow_id": 40, "event": "push",
                             "path": ".github/workflows/validation.yml", "head_sha": "a"*40,
                             "head_branch": "ci/example", "status": "queued", "conclusion": None,
                             "actor": {"id": 20}, "triggering_actor": {"id": 20},
                             "repository": rev, "head_repository": rev},
                     "job_rows": [self.row(k) for k in ROOTS], "complete_page": True,
                     "disposed_jobs": {}, "chosen_job_id": self.ids["auth_2"],
                     "custody": {"image": "a"*64, "original_receipt": "b"*64,
                                 "candidate_policy": "c"*64, "active_selector": "d"*64}}

    def row(self, k):
        return {"id": self.ids[k], "run_id": 30, "run_attempt": 2, "head_sha": "a"*40,
                "name": f"validation / {k}", "labels": [f"runspindle-strix-direct-30-2-{k}"],
                "status": "queued", "runner_id": 0, "runner_name": None, "conclusion": None}

    def disposed(self, *names):
        for name in names:
            row = next(x for x in self.base["job_rows"] if x["id"] == self.ids[name])
            row.update(status="completed", conclusion="success", runner_id=999)
            self.base["disposed_jobs"][row["id"]] = "e"*64

    def test_all_fresh_roots_worker_and_reservation(self):
        for k in ROOTS:
            with self.subTest(k=k):
                self.base["chosen_job_id"] = self.ids[k]
                proof = worker_evidence(self.scope, **self.base)
                reread = copy.deepcopy(self.base)
                reread["job_rows"].reverse()  # REST ordering is not identity.
                self.assertEqual(proof, require_reservation_evidence(self.scope, proof, **reread))
                self.assertEqual(k, proof.logical_name)

    def test_released_dependency_and_aggregate(self):
        self.disposed(*AUTH)
        self.base["job_rows"].append(self.row("mutation_2"))
        self.base["chosen_job_id"] = self.ids["mutation_2"]
        mutation = worker_evidence(self.scope, **self.base)
        require_reservation_evidence(self.scope, mutation, **copy.deepcopy(self.base))
        self.disposed(*PARTITIONS)
        self.base["job_rows"].append(self.row("strix-linux-x64"))
        self.base["chosen_job_id"] = self.ids["strix-linux-x64"]
        aggregate = worker_evidence(self.scope, **self.base)
        require_reservation_evidence(self.scope, aggregate, **copy.deepcopy(self.base))

    def test_old_attempt_label_or_numeric_id_rejected(self):
        for patch in ({"run_attempt": 1}, {"labels": ["runspindle-strix-direct-30-1-quality"]},
                      {"id": 101}):
            with self.subTest(patch=patch):
                d = copy.deepcopy(self.base)
                d["job_rows"][0].update(**patch)
                with self.assertRaises(EvidenceRejected):
                    worker_evidence(self.scope, **d)

    def test_duplicate_name_or_job_id_rejected(self):
        for k in ("id", "name"):
            with self.subTest(key=k):
                d = copy.deepcopy(self.base)
                d["job_rows"][1][k] = d["job_rows"][0][k]
                with self.assertRaises(EvidenceRejected):
                    worker_evidence(self.scope, **d)

    def test_job_unassigned_preview_required(self):
        for patch in ({"runner_id": 100}, {"runner_name": "other"}, {"status": "in_progress"},
                      {"status": "completed", "conclusion": "cancelled", "runner_id": 0}):
            with self.subTest(patch=patch):
                d = copy.deepcopy(self.base)
                d["job_rows"][0].update(**patch)
                with self.assertRaises(EvidenceRejected):
                    worker_evidence(self.scope, **d)

    def test_incomplete_pages_missing_roots_or_foreign_receipts(self):
        for changes in ({"complete_page": False}, {"job_rows": self.base["job_rows"][:-1]},
                        {"disposed_jobs": {900: "e"*64}}):
            with self.subTest(changes=changes):
                with self.assertRaises(EvidenceRejected):
                    worker_evidence(self.scope, **(self.base | changes))

    def test_depends_on_success_and_teardown_not_job_label_only(self):
        self.base["job_rows"].append(self.row("mutation_2"))
        self.base["chosen_job_id"] = self.ids["mutation_2"]
        with self.assertRaises(EvidenceRejected):
            worker_evidence(self.scope, **self.base)
        self.disposed(*AUTH)
        self.base["disposed_jobs"].pop(self.ids["auth_1"])
        with self.assertRaises(EvidenceRejected):
            worker_evidence(self.scope, **self.base)

    def test_expired_or_changed_approved_source_ref_cannot_bind(self):
        for changes in ({"now_unix": 700}, {"workflow_blob": "f"*40}, {"partition_blob": "f"*40},
                        {"run": self.base["run"] | {"head_branch": "ci/elsewhere"}},
                        {"run": self.base["run"] | {"triggering_actor": {"id": 21}}}):
            with self.subTest(changes=changes):
                with self.assertRaises(EvidenceRejected):
                    worker_evidence(self.scope, **(self.base | changes))

    def test_each_custody_pin_is_rechecked_at_reservation(self):
        proof = worker_evidence(self.scope, **self.base)
        for k in self.base["custody"]:
            with self.subTest(k=k):
                changed = self.base | {"custody": self.base["custody"] | {k: "f"*64}}
                with self.assertRaises(EvidenceRejected):
                    require_reservation_evidence(self.scope, proof, **changed)

    def test_new_valid_job_id_or_activation_not_matching_worker_proof(self):
        proof = worker_evidence(self.scope, **self.base)
        d = copy.deepcopy(self.base)
        j = next(x for x in d["job_rows"] if x["id"] == d["chosen_job_id"])
        j["id"] = d["chosen_job_id"] = 555
        self.assertEqual(555, worker_evidence(self.scope, **d).job_id)
        with self.assertRaises(EvidenceRejected):
            require_reservation_evidence(self.scope, proof, **d)
        changed = self.base | {"custody": self.base["custody"] | {"active_selector": "f"*64}}
        newer = replace(self.scope, active_selector="f"*64)
        worker_evidence(newer, **changed)
        with self.assertRaises(EvidenceRejected):
            require_reservation_evidence(newer, proof, **changed)


if __name__ == "__main__":
    unittest.main()
