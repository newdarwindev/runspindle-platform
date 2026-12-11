"""Bind a closed, distinct E4 provider to the existing worker's historical ABI name."""
import ast
from dataclasses import dataclass
from hashlib import sha256
from importlib.machinery import ModuleSpec
import json
import os
from pathlib import Path
import re
import stat
import sys
from types import ModuleType

from tools import core_successor_launcher as launch
from tools import strix_manager_claim as gate
from tools import strix_core_one_job as provenance

_ABI = "_runspindle_reviewed_custody_v2"
_LEGACY_GATE = "runner_fleet.custody_transition_gate"
_LEAF = "custody_transition_gate"


class AbiRefused(ValueError):
    """Candidate code cannot replace or inherit a previously loaded custody ABI."""


def _need(ok, reason):
    if not ok:
        raise AbiRefused(reason)


@dataclass(frozen=True)
class DetachedAbiPins:
    directory_identity: tuple[int, int]
    manifest_sha256: str
    previous_gate_sha256: str


def _hash(raw):
    return sha256(raw).hexdigest()


def _manifest(raw, pins):
    _need(type(pins) is DetachedAbiPins and gate.pin(pins.manifest_sha256)
          and gate.pin(pins.previous_gate_sha256) and _hash(raw)==pins.manifest_sha256,
          "unreviewed detached ABI manifest")
    value=json.loads(raw)
    _need(type(value) is dict and set(value)=={"authority_generation","load_order","files"}
          and gate.raw(value)==raw and type(value["authority_generation"]) is int
          and value["authority_generation"]==4, "only a separately reviewed E4 provider")
    order,files=value["load_order"],value["files"]
    _need(type(order) is list and 0<len(order)<=48
          and all(type(x) is str and re.fullmatch(r"[a-z][a-z0-9_]*",x) is not None for x in order)
          and len(set(order))==len(order) and order[-1]==_LEAF and type(files) is dict
          and set(files)=={x+".py" for x in order} and all(gate.pin(x) for x in files.values()),
          "incomplete or ambiguous isolated provider import schema")
    _need(files[_LEAF+".py"]!=pins.previous_gate_sha256,"old E3 gate bytes cannot be imported as E4")
    return order, files


def _sealed_sources(directory_fd, order, files):
    sources={}
    for name in order:
        path=name+".py"
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=directory_fd)
        with os.fdopen(fd,"rb") as stream:
            st=os.fstat(fd)
            _need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and 0<st.st_size<=4_194_304,
                  "unsealed ABI source node")
            raw=stream.read(4_194_305)
            _need(len(raw)==st.st_size and _hash(raw)==files[path],"ABI source drift on reopen")
            sources[name]=raw
    tree=ast.parse(sources[_LEAF])
    pins=[node.value.value for node in tree.body if isinstance(node,ast.Assign)
          and any(isinstance(target,ast.Name) and target.id=="AUTHORITY_GENERATION"
                  for target in node.targets) and isinstance(node.value,ast.Constant)]
    _need(len(pins)==1 and type(pins[0]) is int and pins[0]==4,
          "provider generation is not declared before import")
    namespaces=[node.value.value for node in tree.body if isinstance(node,ast.Assign)
                and any(isinstance(target,ast.Name) and target.id=="AUTHORITY_NAMESPACE"
                        for target in node.targets) and isinstance(node.value,ast.Constant)]
    _need(namespaces==["dispatcher-transition-epoch4"],"new E4 authority namespace not declared")
    return sources


def _load(directory_fd, pins, manifest_raw, *, owner, immutable, legacy_aliases=()):
    """Production enters only via load_reviewed_e4; scratch fixture is separate."""
    _need(not any(name==_ABI or name.startswith(_ABI+".") or name==_LEGACY_GATE
                  for name in sys.modules), "custody ABI already bound; require a fresh isolated process")
    order,files=_manifest(manifest_raw,pins)
    launch.verify_closed_tree(directory_fd,files,identity=pins.directory_identity,
                              owner=owner,immutable=immutable)
    sources=_sealed_sources(directory_fd,order,files)
    root=Path(os.readlink(f"/proc/self/fd/{directory_fd}"))
    _need(root.is_absolute() and root.resolve(strict=True)==root,"detached ABI source path alias")
    package=ModuleType(_ABI)
    package.__package__=_ABI
    # The relative import set is the exact loaded modules only, never a search path.
    package.__path__=[]
    package.__spec__=ModuleSpec(_ABI,loader=None,is_package=True)
    sys.modules[_ABI]=package
    inserted=[_ABI]
    try:
        for short,module,expected_source_sha in legacy_aliases:
            name=_ABI+"."+short
            original="runner_fleet."+short
            _need(short in ("image_maintenance","ordinary_generation") and name not in sys.modules
                  and short not in order and module.__name__==original
                  and sys.modules.get(original) is module,"not the genuine already-pinned legacy helper")
            provenance.read_pin(Path(module.__file__).resolve(strict=True),expected_source_sha)
            sys.modules[name]=module  # reference the genuine helper, never replace the original
            inserted.append(name)
            setattr(package,short,module)
        for short in order:
            name=_ABI+"."+short
            _need(name not in sys.modules,"unexpected early relative provider import")
            file=root/(short+".py")
            module=ModuleType(name)
            module.__package__=_ABI
            module.__file__=str(file)
            module.__spec__=ModuleSpec(name,loader=None,origin=str(file))
            sys.modules[name]=module
            inserted.append(name)
            setattr(package,short,module)
            exec(compile(sources[short],str(file),"exec"),module.__dict__)
        provider=sys.modules[_ABI+"."+_LEAF]
        _need(type(provider.AUTHORITY_GENERATION) is int and provider.AUTHORITY_GENERATION==4
              and provider.AUTHORITY_NAMESPACE=="dispatcher-transition-epoch4"
              and type(provider.TransitionGate) is type
              and provider.TransitionGate.__module__==provider.__name__,
              "foreign provider type or generation loaded")
        return provider
    except BaseException:
        for name in reversed(inserted):
            sys.modules.pop(name,None)
        raise


def load_reviewed_e4(directory_fd, pins, manifest_raw, legacy_aliases):
    """Unregistered reduced worker binding; pins come from the protected external wrapper.

    The caller must already have verified the bootstrap, interpreter and
    non-ABI dependencies. No legitimate caller can inherit module caches
    from the old worker. This code neither issues nor accepts authority.
    """
    _need(os.geteuid()!=0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
          "require the independently pinned isolated worker without bytecode or site imports")
    _need(type(legacy_aliases) is tuple and tuple(x[0] for x in legacy_aliases)
          == ("image_maintenance","ordinary_generation"),"missing the two independently pinned v1 helpers")
    return _load(directory_fd,pins,manifest_raw,owner=0,immutable=True,legacy_aliases=legacy_aliases)
