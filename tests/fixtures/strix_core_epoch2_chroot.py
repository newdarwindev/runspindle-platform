"""Privileged fixture kernel. Run only inside a disposable, private chroot.

The wrapper must copy reviewed source and frozen readbacks to /work and
must never bind a production fleet /opt, /var/lib, /home, or service bus.
"""
import os
from pathlib import Path

if __name__ != "__main__":
    raise SystemExit("this fixture is never imported by production code")
mark = Path("/work/.offline-core-serial-fixture")
root = Path("/").stat()
if not mark.is_file() or mark.read_text().strip() != f"{root.st_dev}:{root.st_ino}":
    raise SystemExit("refusing a non-fixture filesystem")
if any(line.split(":", 1)[0].strip() != "lo"
       for line in Path("/proc/net/dev").read_text().splitlines()[2:] if ":" in line):
    raise SystemExit("refusing a fixture with an external network interface")
if Path("/run/systemd/private").exists():
    raise SystemExit("refusing a fixture with a system service bus")

import os,sys,stat,hashlib,json
from pathlib import Path as P
from types import SimpleNamespace as A
sys.path[:0]=["/opt/runspindle-fleet/core-serial-epoch2/worker","/opt/runspindle-fleet/tools"]
from runner_fleet import image_maintenance as im, ordinary_generation as og, stage_image as stage, state as legacy
from core_custody_epoch2 import custody_coexistence as boot, custody_transition_issuer as issuer
from tools import strix_pilot as worker, strix_core_custody_launcher as launch
def sha(x): return hashlib.sha256(x).hexdigest()
def ok(x,m):
 if not x: raise RuntimeError(m)
def denied(f,needle):
 try: f()
 except (ValueError,RuntimeError) as e: ok(needle in str(e),repr(e))
 else: raise RuntimeError("unexpected success: "+needle)
def ids(p):
 s=p.stat(); return dict(device=s.st_dev,inode=s.st_ino,uid=s.st_uid,gid=s.st_gid,mode=stat.S_IMODE(s.st_mode))
m=im.ImageMaintenance.production(); g=m.group_gid; v=boot.PRODUCTION_V2_ROOT; ledger=boot.PRODUCTION_LEDGER
images=m.lock_path.parent; c=og.canonical
old=boot.V1_SNAPSHOT; new=P(worker.__file__)
from tools import strix_core_one_job as envelope, strix_core_serial_route as normal, strix_core_epoch2_supervisor as e2
for item in (old,envelope.ARCHIVE_WIRE):
 os.chown(item,0,g)
 m.seal_file(item,0,0o440)
oh=sha(old.read_bytes()); nh=sha(new.read_bytes())
def seal(p,b,immutable=True):
 p.write_bytes(b); os.chown(p,0,g); p.chmod(0o440)
 if immutable: m.seal_file(p,0,0o440)
 return sha(b)
m.lock_path.write_bytes(im.LOCK_BYTES_PREFIX+b"0123456789abcdef0123456789abcdef\n")
os.chown(m.lock_path,0,g); m.lock_path.chmod(0o660)
policy=dict(protocol=im.PROTOCOL,version=1,lock_path=str(m.lock_path),
 lock_identity=ids(m.lock_path)|{"sha256":sha(m.lock_path.read_bytes())},
 source_participants=im.source_fingerprints()|{"dispatcher":oh},
 external_participants={"out-of-band-overlay-maintenance":sha(b"isolated fixture")})
ph=seal(m.policy_path,c(policy),False)
s=legacy.State(ledger); s.db.close(); manager=ledger/"manager.lock"; manager.touch(mode=0o600)
for p in (ledger,ledger/"fleet.sqlite",manager): os.chown(p,1000,1000)
rl=stage.ReadOnlyStagingLedger(ledger)
data=b"synthetic immutable media\n"; fh=sha(data)
image,manifest,receipt=og.paths(images,fh)
with m.locked(exclusive=True,participant="stage_image"):
 stage._new_generation_directory(m,image.parent)
 seal(image,data); seal(manifest,c(dict(fixture=True,sha256=fh)))
 v1=og.certificate(m,image,manifest,fh,og.freeze_legacy(rl.all_resources()))
 h1=seal(receipt,c(v1))
retained={p:p.read_bytes() for p in (image,manifest,receipt,m.policy_path)}
state=v/"state.py"; sh=sha(state.read_bytes()); p2=json.loads(c(policy))
p2["source_participants"].update(dispatcher=nh,state=sh)
candidate=dict(dispatcher_sha256=nh,writer_policy_sha256=sha(c(p2)),
 verifier_sha256=sha(c({n:sha((v/n).read_bytes()) for n in ("custody_transition.py","custody_transition_gate.py")})))
cohort=normal.COHORT
scope="strix-ordinary-serial"
record=c(dict(version=2,scope=scope,epoch=2,candidate=candidate,
 predecessor=dict(receipt_sha256=h1,dispatcher_sha256=oh,writer_policy_sha256=ph),
 preserved={n:v1[n] for n in ("image_sha256","image_identity","manifest_sha256","manifest_identity","directory_identity","custody_lock","legacy_boundary")}))
selector=c(dict(epoch=2,record_sha256=sha(record),legacy_receipt_sha256=h1,legacy_dispatcher_sha256=oh,job_cohort=cohort,**candidate))
approval=c(dict(version=2,scope=scope,epoch=2,image_sha256=fh,legacy_receipt_sha256=h1,
 legacy_dispatcher_path=str(old),legacy_dispatcher_sha256=oh,dispatcher_path=str(new),state_source_path=str(state),state_source_sha256=sh,
 issuer_sha256=sha(P(issuer.__file__).read_bytes()),selector_sha256=sha(selector),job_cohort=cohort,
 ledger_path=str(ledger),manager_lock=ids(manager),**candidate))
old_gen=images/"dispatcher-transition-v2"
old_gen.mkdir(mode=0o750)
old_file=old_gen/"selection.json"
old_b=b"revoked epoch-one sealed evidence, isolated fixture"
old_d=seal(old_file,old_b)
ap=images/"dispatcher-transition-epoch2-approvals"; ap.mkdir(); ap.chmod(0o750); os.chown(ap,0,g)
pin=sha(approval); seal(ap/(pin+".json"),approval)
with m.locked(exclusive=True,participant="stage_image"):
 ok(issuer.publish_reviewed_transition(m,rl,pin)==sha(selector),"selector wrong")
 ok(issuer.verify_original_rollback(m,rl,pin)==oh,"v1 rollback differs")
 denied(lambda:issuer.publish_reviewed_transition(m,rl,pin),"issuer_target_already_exists")
print("real_publisher_and_v1_rollback=PASS",flush=True)
active=seal(v/boot.ACTIVATION_NAME,c(dict(version=2,selector_sha256=sha(selector),legacy_policy_sha256=ph,
 legacy_dispatcher=str(old),dispatcher=str(new),ledger=str(ledger),dispatcher_sha256=nh,
 modules={mod:sha((v/(mod+".py")).read_bytes()) for mod in boot.MODULES})))
import subprocess
root_adapters=Path("/opt/runspindle-fleet/tools/core_custody_epoch2")
files={str(p):sha(p.read_bytes()) for parent in (e2.SOURCE/"tools",root_adapters,v)
       for p in parent.rglob("*.py") if p.is_file()}
packet=c({"epoch":2,"target":e2.TARGET,"activation_sha256":active,
          "selector_sha256":sha(selector),"source_closure":files})
packet_sha=seal(e2.ROOT/"plan.json",packet)
ok(e2.installation(packet_sha)==json.loads(packet),"epoch2 immutable packet inspection failed")
call=["/usr/bin/python3","-I","-B",str(e2.SCRIPT),"inspect",packet_sha]
subprocess.run(call,check=True)
old_claim_before=e2.OLD_CLAIM.read_bytes()
ok(sha(old_claim_before)==normal.SPENT_CLAIM_SHA and e2.OLD_CLAIM.stat().st_mode&0o777==0o400,
   "original claim custody drift")
from unittest.mock import patch
from tools.runner_fleet.github_jobs import Route
facts=json.loads(P("/work/normal-fixture.json").read_bytes())
claim_raw=P("/work/exact-claim.json").read_bytes()
core=Route(normal.REPOSITORY,normal.REPOSITORY_ID,normal.WORKFLOW,normal.WORKFLOW_BLOB)
stage_fixture=[x for x in facts["jobs"] if x["status"]=="queued"]
def actual_pick(routes,cursor,*,exclude):
 with patch.multiple(worker,github_rate_limit_delay=lambda *a,**k:0,
   inventory=lambda *a,**kw:[{"id":normal.RUN}],
   queued_jobs=lambda _api,route,rid,**kw:(A(workflow_blob=normal.WORKFLOW_BLOB),stage_fixture),
   queue_listing_api=lambda *_:{"workflow_runs":[]}):
  return worker.next_queued_job(routes,cursor,exclude=exclude)
def clickonly(rows=stage_fixture,metadata=facts["run"]):
 return normal.pick_existing(actual_pick,[core],0,run=metadata,workflow_blob=normal.WORKFLOW_BLOB,
     rows=rows,claim_raw=claim_raw)
ok(e2.first(facts["run"],stage_fixture,stage_fixture,claim_raw)==e2.TARGET,"epoch target differs")
without_first=[j for j in stage_fixture if j["id"]!=e2.TARGET]
denied(lambda:e2.first(facts["run"],without_first,without_first,claim_raw),"first automatic")
witness=P("/work/witness")
witness.mkdir(mode=0o700)
first_marker=e2.mark_once(witness,"f"*64,e2.TARGET)
denied(lambda:e2.mark_once(witness,"e"*64,e2.TARGET),"already consumed")
ok(len(first_marker)==64 and sha(claim_raw)==normal.SPENT_CLAIM_SHA,"claim witness changed")
selection=clickonly()
ok(selection.item==(0,normal.RUN,min(normal.JOBS)) and selection.mode=="serial-core","exact watcher pick differs")
denied(lambda:clickonly(stage_fixture+[stage_fixture[0]|{"id":991}]),"unexpected queued job")
denied(lambda:clickonly(metadata=facts["run"]|{"run_attempt":2}),"exact workflow run differs")
jobid=selection.item[2]
args=A(lane="direct",route=core,run_id=normal.RUN,job_id=jobid)
def api(method,path):
 ok(method=="GET" and path==f"/repos/{normal.REPOSITORY}/contents/validation-partitions.json?ref={normal.HEAD}","policy read widened")
 return facts["policy"]
def reader(call):
 kid=os.fork()
 if kid==0:
  try:
   os.setgroups([g]); os.setgid(1000); os.setuid(1000)
   call();os._exit(0)
  except Exception:
   import traceback; traceback.print_exc(); os._exit(1)
 _,status=os.waitpid(kid,0); ok(status==0,"reduced UID phase failed")
def reserve_serial():
 ok(worker.STANDARD_GUEST_MEMORY_LIMIT==normal.GUARD["memory_limit_bytes"],"serial memory guard changed")
 helper=P("/opt/runspindle-fleet/tools/runner_fleet/host_helper.py").read_text()
 ok('"RuntimeMaxSec=1500"' in helper,"host lifetime guard changed")
 chosen=normal.prepare_child(envelope.read_pin,args,core,facts["run"],normal.WORKFLOW_BLOB,stage_fixture,host_guard=normal.GUARD)
 normal.validate_boundary(api,core,chosen,facts["manifest"],facts["manifest"]["sha256"])
 envelope.prepare_archive_wire(worker)
 h=boot.prepare_candidate(m,active,executing_dispatcher=new,v2_root=v)
 ok(h.gate.expected_selector_sha256==sha(selector),"new epoch selector was not measured")
 s=worker.open_dispatch_state(args,args.route,legacy.State,ledger,h,smoke=None,expanded=False,prepared=False,compact=False)
 try:
  job={"repository":cohort["repository"],"id":jobid,"run_attempt":normal.ATTEMPT,"head_sha":normal.HEAD}
  details=dict(image_path=str(image),image_sha256=fh,run_id=normal.RUN,workflow_id=normal.WORKFLOW)
  ji=worker.custody_gate_module(h.gate).job_identity(job,normal.RUN,normal.WORKFLOW,normal.REPOSITORY)
  with s.lock():
   proof=worker.require_root_image_maintenance_coordination(s,image,fh,ji)
   denied(lambda:worker.reserve_direct_job(s,job|{"id":normal.SPENT_JOB},details,{},custody_proof=proof),"invalid durable image reference")
   ok(not s.active(),"spent claim reserved a slot")
   row=worker.reserve_direct_job(s,job,details,{},custody_proof=proof)
   ok(len(s.active())==1 and row["requested_job"]==jobid,"serial durable reservation differs")
   denied(lambda:s.update(row,"destroyed",retention_custody_verified=False),"verified retention custody")
 finally:s.db.close()
reader(reserve_serial)
rows=rl.all_resources(); ok(len(rows)==1 and rows[0]["requested_job"]==jobid,"wrong exact row")
with m.locked(exclusive=True,participant="stage_image"):
 denied(lambda:issuer.verify_original_rollback(m,rl,pin),"issuer_active_or_uncertain_resource")
from runner_fleet import ordinary_archive_receipt as proof
custody_root=P(proof.ROOT); custody_root.mkdir(mode=0o711); custody_root.chmod(0o711)
resource=rows[0]["id"]; archive=custody_root/resource; archive.mkdir(mode=0o500); archive.chmod(0o500)
log=archive/"serial.log"; raw=b"synthetic fixture only, no guest output"
log.write_bytes(raw); log.chmod(0o400); m.seal_file(log,0,0o400)
read=proof.read_receipt(resource)
wire_ns={"__name__":"test_wire"}
exec(compile(envelope.ARCHIVE_WIRE.read_bytes(), str(envelope.ARCHIVE_WIRE), "exec"),wire_ns)
evidence={"guest_payload_disposal_complete":True,"retention_custody_verified":True,
    "image_retained_dependencies_v1":[],"guest_payload_disposal":{"serial_sha256":sha(raw),
    "files":{"serial.log":read["serial"]["identity"]}}}
saved={"id":resource,"details":evidence}
wire_ns["verify_record"](saved,sha(raw),proof.read_receipt)
denied(lambda:wire_ns["verify_record"](saved,"0"*64,proof.read_receipt),"wrong serial checksum")
def cleanup_worker():
 s=legacy.State(ledger);s.image_maintenance=m
 try:
  with s.lock():
   s.update(rows[0],"cleaning")
   s.update(rows[0],"destroyed",**evidence)
  done=s.all_resources()
  ok(not s.active() and len(done)==1 and done[0]["phase"]=="destroyed"
       and done[0]["details"]["image_reference_v1"]["state"]=="released","fixture teardown differs")
 finally:s.db.close()
reader(cleanup_worker)
with m.locked(exclusive=True,participant="stage_image"):
 ok(issuer.verify_original_rollback(m,rl,pin)==oh,"original rollback proof failed after teardown")
ok(all(p.read_bytes()==raw for p,raw in retained.items()),"v1 bytes changed")
ok(m.immutable_file(receipt,0,mode=0o440),"original lost seal")
ok(old_file.read_bytes()==old_b and sha(old_file.read_bytes())==old_d
   and m.immutable_file(old_file,0,mode=0o440),"preserved epoch-1 sealed evidence changed")
ok(e2.OLD_CLAIM.read_bytes()==old_claim_before and not e2.HELD.exists(),"prior or live claim changed")
active_name=v/boot.ACTIVATION_NAME
retired=v/"withdrawn-fixture-e2.json"
subprocess.run(["/usr/bin/chattr","-i",str(active_name)],check=True)
im._rename_noreplace(active_name,retired)
m.seal_file(retired,0,0o440)
denied(lambda:e2.installation(packet_sha),"no approved epoch-2 activation")
ok(sha(retired.read_bytes())==active and sha(old_file.read_bytes())==old_d,"fixture rollback evidence differs")
print("epoch2_cli_active_inspect=PASS no_activation_after_rollback=PASS old_epoch_no_write=PASS")
print("normal_watcher_pick=149039842000 startup_UID1000=PASS exact_policy_two_reads=PASS serial_reservation=1 fixture_destruction=PASS auth_2_refused=PASS scope_controls=PASS")
