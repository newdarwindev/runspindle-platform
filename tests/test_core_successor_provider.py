"""Full additive gate shape with a frozen predecessor fixture; no protected objects."""
from contextlib import nullcontext
from hashlib import sha256
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from tests import test_strix_custody_transition as witness
from tools import core_successor_gate_abi as abi
from tools import core_successor_provider_binding as binder
from tools import strix_core_serial_route as scope
from tools import strix_manager_claim as manager
from tools import strix_pilot as worker


_V1 = """from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
class ImageMaintenance:
    def __init__(self,root,policy):
        self.trusted_root,self.lock_path,self.owner_uid,self.test_only=root,root/"lock",0,True
        self.policy=policy
    def held_policy(self): return self.policy
    def locked(self,**kwargs): return nullcontext()
def _trusted_parent(parent,*a,**kw):
    if parent.resolve(strict=True)!=parent: raise ValueError("fixture alias")
def sha256_file(path): return sha256(Path(path).read_bytes()).hexdigest()
"""
_GENERATION = """from pathlib import Path
def _bundle_file(maintenance,path,*,read=False): return path, path.read_bytes()
def paths(root,image):
    image_dir=root/"ordinary-generation-v1"/("sha256-"+image)
    return image_dir/("sha256-"+image+".qcow2"),image_dir/"manifest.json",image_dir/"receipt.json"
def verify_admission(maintenance,rows,image,sha):
    if rows: raise ValueError("fixture live rows")
"""


class AdditiveProviderTests(TestCase):
    def clean_imports(self):
        for name in list(sys.modules):
            if name==abi._ABI or name.startswith(abi._ABI+"."):
                sys.modules.pop(name)

    def setUp(self):
        temp=TemporaryDirectory()
        root=Path(temp.name)
        self.addCleanup(temp.cleanup)
        frame=root/"closed"
        frame.mkdir()
        def unseal():
            frame.chmod(0o755)
        self.addCleanup(unseal)
        self.addCleanup(self.clean_imports)
        top=Path(__file__).resolve().parents[1]
        fields={
            "image_maintenance.py":_V1.encode(),
            "ordinary_generation.py":_GENERATION.encode(),
            "custody_transition.py":(top/"tools/core_custody_epoch3/custody_transition.py").read_bytes(),
            "custody_transition_gate.py":(top/"tools/core_custody_epoch4/custody_transition_gate.py").read_bytes(),
        }
        for name,raw in fields.items():
            leaf=frame/name
            leaf.write_bytes(raw)
            leaf.chmod(0o444)
        frame.chmod(0o555)
        raw=manager.raw({"authority_generation":4,
            "load_order":[key.removesuffix(".py") for key in fields],
            "files":{key:sha256(value).hexdigest() for key,value in fields.items()}})
        fd=os.open(frame,os.O_RDONLY|os.O_DIRECTORY)
        self.addCleanup(os.close,fd)
        self.provider=abi._load(fd,abi.DetachedAbiPins(
            (frame.stat().st_dev,frame.stat().st_ino),sha256(raw).hexdigest(),"0"*64,
        ),raw,owner=os.getuid(),immutable=False)
        self.root=root
        self.worker_src=root/"worker.py"
        self.worker_src.write_bytes(b"separate worker")
        self.state_src=root/"state.py"
        self.state_src.write_bytes(b"separate state")
        base=witness.TransitionTest()
        base.setUp()
        self.legacy=base.legacy
        self.job=base.job | {"repository":scope.REPOSITORY}
        self.legacy_policy={"source_participants":{"dispatcher":"1"*64,"state":"2"*64}}
        self.legacy["writer_policy_sha256"]=sha256(manager.raw(self.legacy_policy)).hexdigest()
        self.image=base.image_sha
        self.images=self.provider.paths(root,self.image)
        self.images[0].parent.mkdir(parents=True)
        self.images[0].write_bytes(b"synthetic image")
        self.images[2].write_bytes(manager.raw(self.legacy))
        self.previous_dir=root/"dispatcher-transition-epoch3"
        self.previous_dir.mkdir()
        self.next_dir=root/"dispatcher-transition-epoch4"
        self.next_dir.mkdir()
        common={"legacy_receipt_sha256":sha256(self.images[2].read_bytes()).hexdigest(),
                "legacy_dispatcher_sha256":"1"*64}
        old={"epoch":3,"record_sha256":"3"*64}|common
        self.old_raw=manager.raw(old)
        (self.previous_dir/"selection.json").write_bytes(self.old_raw)
        source_hash=sha256(self.worker_src.read_bytes()).hexdigest()
        candidate_writer={"source_participants":{
            "dispatcher":source_hash,"state":sha256(self.state_src.read_bytes()).hexdigest(),
        }}
        (self.next_dir/"writer-policy.json").write_bytes(manager.raw(candidate_writer))
        verifier=sha256(manager.raw({name:sha256(fields[name]).hexdigest() for name in (
            "custody_transition_gate.py","custody_transition.py",
        )})).hexdigest()
        candidate={"dispatcher_sha256":source_hash,"verifier_sha256":verifier,
                   "writer_policy_sha256":sha256(manager.raw(candidate_writer)).hexdigest()}
        self.record={
            "version":2,"scope":self.provider.SCOPE,"epoch":4,
            "predecessor":{"receipt_sha256":common["legacy_receipt_sha256"],"dispatcher_sha256":"1"*64,
                           "writer_policy_sha256":self.legacy["writer_policy_sha256"]},
            "candidate":candidate,"preserved":{k:self.legacy[k] for k in (
                "image_sha256","image_identity","manifest_sha256","manifest_identity","directory_identity",
                "custody_lock","legacy_boundary",
            )},
        }
        raw_record=manager.raw(self.record)
        digest=sha256(raw_record).hexdigest()
        (self.next_dir/("sha256-"+digest+".json")).write_bytes(raw_record)
        self.selected=common | candidate | {
            "epoch":4,"record_sha256":digest,"predecessor_selector_sha256":sha256(self.old_raw).hexdigest(),
            "launch_approval_sha256":"4"*64,
            "job_cohort":{k:v for k,v in self.job.items() if k!="id"} | {"job_ids":[self.job["id"]]},
        }
        self.maintenance=self.provider.ImageMaintenance(root,self.legacy_policy)
        self.state=SimpleNamespace(image_maintenance=self.maintenance,all_resources=lambda:[])

    def new_gate(self, selected=None):
        raw=manager.raw(self.selected if selected is None else selected)
        (self.next_dir/"selection.json").write_bytes(raw)
        return self.provider.TransitionGate(
            self.worker_src,self.state_src,sha256(raw).hexdigest(),sha256(self.old_raw).hexdigest(),
            "4"*64,"5"*64,self.job["id"],
        )

    def get_proof(self, created):
        return created.worker(self.state,self.images[0],self.image,self.worker_src,self.job)

    def test_new_provider_actual_worker_abi_and_both_proof_checks(self):
        candidate=self.new_gate()
        self.assertIs(worker.custody_gate_module(candidate),self.provider)
        with self.assertRaises(ValueError): self.get_proof(candidate)
        candidate.accept_authenticated_ack("5"*64,"6"*64)
        proof=self.get_proof(candidate)
        self.assertEqual(proof.admission.epoch,4)
        final=candidate.reservation(self.state,self.images[0],self.image,self.state_src,self.job,proof)
        self.assertEqual(final,proof.admission)

    def test_e3_never_authorizes_and_multi_job_or_other_pin_refused(self):
        for edit in (
            {"epoch":3}, {"launch_approval_sha256":"0"*64},
            {"predecessor_selector_sha256":"0"*64},
            {"job_cohort":self.selected["job_cohort"]|{"job_ids":[self.job["id"],99]}},
        ):
            created=self.new_gate(self.selected|edit)
            created.accept_authenticated_ack("5"*64,"6"*64)
            with self.assertRaises(ValueError): self.get_proof(created)

    def test_proof_discards_replay_and_fresh_evidence_drift(self):
        candidate=self.new_gate()
        with self.assertRaises(ValueError):
            candidate.accept_authenticated_ack("0"*64,"6"*64)
        candidate.accept_authenticated_ack("5"*64,"6"*64)
        proof=self.get_proof(candidate)
        with self.assertRaises(ValueError):
            candidate.accept_authenticated_ack("5"*64,"6"*64)
        (self.previous_dir/"selection.json").write_bytes(self.old_raw+b" ")
        with self.assertRaises(ValueError):
            candidate.reservation(self.state,self.images[0],self.image,self.state_src,self.job,proof)

    def test_external_activation_pin_and_generation_independent_of_fixture_inputs(self):
        pins=binder.DetachedProviderPins(
            "f"*64,"core-successor-epoch4","1"*64,"2"*64,"3"*64,"4"*64,"5"*64,"6"*64,801,
        )
        value={"kind":"external-core-successor-versioned-binding","generation":4,
               "old_provenance_selector_sha256":"1"*64,"new_selector_sha256":"2"*64,
               "launch_approval_sha256":"3"*64,"request_sha256":"4"*64,
               "worker_sha256":"5"*64,"state_sha256":"6"*64,"first_quality_job_id":801,
               "ledger":str(self.root/"ledger")}
        from dataclasses import replace
        raw=manager.raw(value)
        self.assertEqual(binder._activation(replace(pins,activation_sha256=sha256(raw).hexdigest()),raw),
                         self.root/"ledger")
        for change in ({"generation":3},{"first_quality_job_id":802},{"new_selector_sha256":"1"*64}):
            raw=manager.raw(value|change)
            with self.assertRaises(binder.ProviderRefused):
                binder._activation(replace(pins,activation_sha256=sha256(raw).hexdigest()),raw)
