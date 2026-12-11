"""Actual E4 standalone child assembly; private closed config and root custody required."""
import ast
import fcntl
from hashlib import sha256
import importlib
from importlib.machinery import ModuleSpec, PathFinder
from importlib.abc import MetaPathFinder, Loader
import json
import os
from pathlib import Path
import stat
import struct
import sys

from tools import core_successor_activation_handoff as wire
from tools import core_successor_gate_abi as abi
from tools import core_successor_worker_entry as entry
from tools import strix_core_custody_launcher as legacy
from tools import strix_core_one_job as provenance
from tools import strix_manager_claim as claim
from tools import strix_pilot as worker


class RuntimeRefused(ValueError):
    pass


def _need(ok,why):
    if not ok:
        raise RuntimeRefused(why)


class _ExactLegacySources(MetaPathFinder,Loader):
    """Use verified source bytes for the legacy namespace, never on-disk pyc."""
    def __init__(self,directory,sources):
        self.directory=directory
        self.sources=sources

    def find_spec(self,fullname,path=None,target=None):
        if fullname=="runner_fleet":
            leaf="__init__.py"
        elif fullname.startswith("runner_fleet."):
            leaf=fullname.removeprefix("runner_fleet.")+".py"
        else:
            spec=PathFinder.find_spec(fullname,path,target)
            locations=[] if spec is None else list(spec.submodule_search_locations or ())
            if spec is not None and isinstance(spec.origin,str): locations.append(spec.origin)
            _need(not any(Path(p).is_relative_to(self.directory.parent) for p in locations),
                  "unreviewed absolute import from the legacy source root")
            return None
        _need(leaf in self.sources and leaf!="custody_transition_gate.py",
              "unreviewed legacy transitive import or historical executable gate")
        spec=ModuleSpec(fullname,self,origin=str(self.directory/leaf),
                        is_package=(fullname=="runner_fleet"))
        spec.has_location=True
        if fullname=="runner_fleet":
            spec.submodule_search_locations=[str(self.directory)]
        return spec

    def create_module(self,spec):
        return None

    def exec_module(self,module):
        name=module.__name__
        leaf="__init__.py" if name=="runner_fleet" else name.removeprefix("runner_fleet.")+".py"
        raw=self.sources[leaf]
        exec(compile(raw,module.__file__,"exec",dont_inherit=True),module.__dict__)


def _read_closed_root_file(closure_fd, leaf):
    fd=os.open(leaf,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=closure_fd)
    with os.fdopen(fd,"rb") as source:
        st=os.fstat(fd)
        flags=struct.unpack("I",fcntl.ioctl(fd,0x80086601,struct.pack("I",0)))[0]
        _need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1
              and stat.S_IMODE(st.st_mode)==0o444 and flags&0x10 and
              "system.posix_acl_access" not in os.listxattr(fd) and 0<st.st_size<=65536,
              "worker runtime config must be independently sealed in closure")
        raw=source.read(65537)
        _need(len(raw)==st.st_size,"worker runtime config length drift")
        return raw


def _config(raw):
    data=json.loads(raw)
    _need(type(data) is dict and set(data)=={"version","legacy_sources","abi_manifest",
            "previous_gate_sha256","custody_path","custody_identity","manager_path","manager_identity",
            "prior_canary_job","prior_canary_runner","baseline_job","baseline_runner"}
          and data["version"]==1 and type(data["version"]) is int and claim.raw(data)==raw
          and claim.pin(data["previous_gate_sha256"]) and type(data["legacy_sources"]) is dict
          and type(data["abi_manifest"]) is dict,"unreviewed detached worker runtime configuration")
    return data


def _bind_legacy(config):
    path=legacy.V1_TOOLS/"runner_fleet"
    _need(not any(k=="runner_fleet" or k.startswith("runner_fleet.") for k in sys.modules),
          "legacy package must not pre-exist in child interpreter")
    pins=config["legacy_sources"]
    _need(1<=len(pins)<=128 and {"__init__.py",*[
          k+".py" for k in legacy.LEGACY_IMPORTS
    ]}<=pins.keys(),"actual legacy transitive closure is incomplete")
    actual={p.name for p in path.iterdir() if p.suffix==".py"}
    _need(set(pins)==actual,"installed legacy source map is not exact")
    verified={}
    for leaf,digest in sorted(pins.items()):
        _need(Path(leaf).name==leaf and leaf.endswith(".py") and claim.pin(digest),
              "invalid legacy module pin")
        verified[leaf]=provenance.read_pin(path/leaf,digest)
        ast.parse(verified[leaf],filename=str(path/leaf))
    sys.meta_path.insert(0,_ExactLegacySources(path,verified))
    legacy.prepare_worker_startup_imports(provenance.read_pin)
    return tuple((key,importlib.import_module("runner_fleet."+key),pins[key+".py"])
                 for key in ("image_maintenance","ordinary_generation"))


def _provider(closure_fd, data, aliases):
    root=Path(os.readlink(f"/proc/self/fd/{closure_fd}"))
    directory=root/"tools/core_custody_epoch4"
    _need(directory.resolve(strict=True)==directory,"closed ABI directory alias")
    fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        ident=os.fstat(fd)
        raw=claim.raw(data["abi_manifest"])
        _need(data["abi_manifest"].get("load_order")==[
              "custody_transition","state","custody_transition_gate"],"wrong exact ABI import order")
        return abi.load_reviewed_e4(fd,abi.DetachedAbiPins(
            (ident.st_dev,ident.st_ino),sha256(raw).hexdigest(),data["previous_gate_sha256"],
        ),raw,aliases)
    finally:
        os.close(fd)


def run_closed(channel,closure_fd,authority_fd,raw_request):
    body=json.loads(raw_request)
    _need(type(body) is dict and claim.raw(body)==raw_request and claim.pin(body.get("request_sha256")),
          "missing canonical delivery scope")
    provider_pins,_=wire.receive_reviewed_activation(
        channel,authority_fd,expected_request=body["request_sha256"],
    )
    config=_config(_read_closed_root_file(closure_fd,"worker-runtime.json"))
    aliases=_bind_legacy(config)
    modules=dict((short,module) for short,module,_ in aliases)
    actual=_provider(closure_fd,config,aliases)
    maintenance=modules["image_maintenance"].ImageMaintenance.production()
    _need(Path(config["custody_path"])==maintenance.lock_path,"wrong exact worker custody lock")
    imports=importlib.import_module("runner_fleet.single_probe")
    native=importlib.import_module("tools.runner_fleet.storage_identity")
    _need(Path(config["manager_path"])==imports.STATE_DIRECTORY/"manager.lock",
          "wrong exact worker manager lock")
    _need(type(body["scope"]) is dict,"missing exact launch envelope")
    pins=entry.WorkerPins(
        provider_pins.launch_approval_sha256,body["scope"].get("escrow_sha256"),
        provider_pins.new_selector_sha256,provider_pins.previous_selector_sha256,
        config["abi_manifest"]["files"]["custody_transition_gate.py"],provider_pins.worker_sha256,
        config["prior_canary_job"],config["prior_canary_runner"],config["baseline_job"],config["baseline_runner"],
        Path(config["custody_path"]),tuple(config["custody_identity"]),
        Path(config["manager_path"]),tuple(config["manager_identity"]),
    )
    bound,_=entry._bound_input(raw_request,pins)
    code_root=Path(os.readlink(f"/proc/self/fd/{closure_fd}"))
    routes=worker.load_routes(code_root/"fleet/direct-routes.json")
    _need(len(routes)==1 and entry.scope.scoped_route(routes[0])
          and routes[0].workflow_blob==bound["scope"]["workflow_blob"],"reviewed singleton route drift")
    provenance.prepare_archive_wire(worker)
    provenance.check_archive_authorization()
    base=maintenance.lock_path.parent
    generation=modules["ordinary_generation"]
    def selector_readback():
        return {f"e{i}":generation._bundle_file(
            maintenance,base/f"dispatcher-transition-epoch{i}"/"selection.json",read=True,
        )[1] for i in (3,4)}
    return entry.run_private_handoff_first_quality(
        channel,authority_fd,raw_request,pins,actual,maintenance,selector_readback,
        lambda:worker.observe_capacity(imports.STATE_DIRECTORY,native.storage_identity),
    )
