import types, os, unittest, tempfile
from pathlib import Path
from tools.strix_ordinary import ordinary_archive_wire as wiremod, ordinary_archive_receipt as checkmod, ordinary_serial
R="a"*32
H="b"*64
I=[12,34,56]
class Tests(unittest.TestCase):
 def setUp(self):
  self.res={"id":R,"repository":"runspindle","details":{"workflow_id":8,"guest_payload_disposal_complete":True,"retention_custody_verified":True,"image_retained_dependencies_v1":[],"guest_payload_disposal":{"files":{"serial.log":I},"serial_sha256":H}}}
  self.res.update(slot=0,requested_job=21)
  self.state=types.SimpleNamespace(db=types.SimpleNamespace(execute=lambda *_:types.SimpleNamespace(
    fetchone=lambda:(0,21,"cleaning",__import__("json").dumps({
      "guest_payload_disposal_complete":True, "retention_custody_verified":True,
      "image_retained_dependencies_v1":[], "guest_payload_disposal":{"files":{"serial.log":I},"serial_sha256":H}})))))
  self.got={"resource":R,"serial":{"identity":I,"sha256":H}}
  self.calls=[]
  self.d=types.SimpleNamespace(ORDINARY_IMAGE_WORKFLOWS={"newdarwindev/runspindle":8},
     dispose_stopped_payload=lambda *args:self.calls.append("old_dispose"),
     seal_retained_archive=lambda *args:self.calls.append("old_seal"))
  self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
  self.root=Path(self.tmp.name)
  self.slot=self.root/"slot";self.slot.mkdir()
  self.backend=types.SimpleNamespace(ROOT=self.root)
  wiremod.wire(self.d, lambda r: self.calls.append("verify") or self.got)
  self.helper=lambda *args:self.calls.append(args)
 def test_new(self):
  del self.res["details"]["guest_payload_disposal"]
  self.d.dispose_stopped_payload(self.state,self.res,self.slot,self.backend)
  self.assertEqual(self.res["details"]["guest_payload_disposal"]["serial_sha256"],H)
  self.d.seal_retained_archive(self.helper,self.backend,self.res,H)
  self.assertEqual(self.calls,["old_dispose",("seal-retained",None,R),"verify"])
 def test_sealed_resume(self):
  wiremod.os.stat # simulate root-only metadata, leave contents private
  retained=self.root/"retained"; retained.mkdir(); (retained/R).mkdir(mode=0o500)
  if os.getuid()!=0:
   from unittest.mock import patch
   with patch.object(Path,"lstat",return_value=types.SimpleNamespace(st_mode=0o40500,st_uid=0)):
    self.d.dispose_stopped_payload(None,self.res,self.slot,self.backend)
    self.d.seal_retained_archive(self.helper,self.backend,self.res,H)
  else:
   self.d.dispose_stopped_payload(None,self.res,self.slot,self.backend)
   self.d.seal_retained_archive(self.helper,self.backend,self.res,H)
  self.assertEqual(self.calls,["verify","verify"])
 def test_legacy_unchanged(self):
  self.res["details"]["workflow_id"]=9
  self.d.dispose_stopped_payload(None,self.res,self.slot,self.backend)
  self.d.seal_retained_archive(self.helper,self.backend,self.res,H)
  self.assertEqual(self.calls,["old_dispose","old_seal"])
 def test_reject_receipt_mismatches(self):
  for diff in ({"identity":[12,99,56],"sha256":H},{"identity":I,"sha256":"c"*64},None):
   self.got["serial"]=diff
   with self.assertRaises(RuntimeError):wiremod.verify_record(self.res,H,lambda _:self.got)
 def test_reject_no_intent(self):
  del self.res["details"]["retention_custody_verified"]
  with self.assertRaises(RuntimeError):wiremod.verify_record(self.res,H,lambda _:self.got)
 def test_reject_leftover(self):
  from unittest.mock import patch
  (self.slot/"unknown").write_text("")
  with patch.object(Path,"lstat",return_value=types.SimpleNamespace(st_mode=0o40500,st_uid=0)):
   with self.assertRaises(RuntimeError):self.d.dispose_stopped_payload(None,self.res,self.slot,self.backend)
  self.assertEqual(self.calls,[])
 def test_reject_path_traversal(self):
  with self.assertRaises(ValueError):checkmod.read_receipt("../x")


class DispatchTests(unittest.TestCase):
 def test_ordinary_child_has_no_batch_and_legacy_excludes_ordinary(self):
  import threading
  from pathlib import Path
  from tempfile import TemporaryDirectory
  from types import SimpleNamespace as NS
  calls=[]
  class Worker:
   exitcode=0
   def __init__(self,target,args): self.target,self.args=target,args
   def start(self): self.target(*self.args)
   def is_alive(self): return False
   def join(self,*args): pass
  with TemporaryDirectory() as td:
   root=Path(td).resolve()
   ordinary=NS(repository="root",workflow_id=1)
   legacy=NS(repository="legacy",workflow_id=2)
   d=NS(FLEET_STATE=root,is_shared_validation_route=lambda route: route is ordinary,
        mixed_slots_enabled=lambda:False,light_slot_enabled=lambda:False,
        third_ordinary_slot_enabled=lambda:False,RoutingError=ValueError,
        get_context=lambda _:NS(Event=threading.Event,Process=Worker),
        run_worker=lambda args:calls.append(args),run_parallel=lambda *args,**kw:calls.append(args) or "legacy")
   ordinary_serial.wire_serial(d)
   stop=threading.Event()
   routes=root/"routes.json"
   self.assertEqual(d.run_parallel(routes,[ordinary,legacy],(0,7,9),stop),({0},("root",1)))
   self.assertIsNone(calls[0].batch)
   self.assertEqual(calls[0].job_id,9)
   self.assertEqual(d.run_parallel(routes,[ordinary,legacy],(1,7,8),stop),"legacy")
   self.assertEqual(calls[1][1:3],([legacy],(0,7,8)))
   d.mixed_slots_enabled=lambda:True
   with self.assertRaises(ValueError):d.run_parallel(routes,[ordinary],(0,7,9),stop)
   stop.set()
   self.assertEqual(d.run_parallel(routes,[ordinary],(0,7,9),stop),(set(),("root",1)))

if __name__=="__main__": unittest.main()
