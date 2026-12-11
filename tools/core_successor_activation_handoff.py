"""Pass detached E4 private activation readback to its reduced worker, not authority."""
from dataclasses import asdict
import fcntl
from hashlib import sha256
import json
import os
import stat

from tools import core_successor_provider_binding as provider
from tools import strix_core_one_job as provenance
from tools import strix_manager_claim as claim

_MAX = 65536
_SEALS = (fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)


def _payload(pins, activation):
    provider._activation(pins, activation)
    return claim.raw({"kind":"sealed-private-worker-readback", "version":1,
                      "pins":asdict(pins), "activation":activation.decode("utf8")})


def _make_sealed(raw):
    provider._need(type(raw) is bytes and 0 < len(raw) <= _MAX, "unbounded private worker packet")
    fd=os.memfd_create("reviewed-core-activation",os.MFD_CLOEXEC|os.MFD_ALLOW_SEALING)
    try:
        provider._need(os.write(fd,raw)==len(raw),"incomplete packet write")
        fcntl.fcntl(fd,fcntl.F_ADD_SEALS,_SEALS)
        return fd
    except BaseException:
        os.close(fd)
        raise


def root_activation_bytes(activation_path, pins, *, expected_request):
    """Only the protected issuer/launcher wrapper can supply independent pins."""
    provider._need(os.geteuid()==0 and type(pins) is provider.DetachedProviderPins
                   and claim.pin(expected_request) and pins.request_sha256==expected_request,
                   "not the reviewed root launch request")
    activation = provenance.read_pin(
        provider._activation_path(activation_path,pins),pins.activation_sha256,immutable=True,
    )
    return _payload(pins,activation)


def _read(fd, expected_request, *, owner):
    provider._need(type(fd) is int and fd>=3 and claim.pin(expected_request),
                   "missing private activation fd or pinned launch request")
    st=os.fstat(fd)
    target=os.readlink(f"/proc/self/fd/{fd}")
    provider._need(stat.S_ISREG(st.st_mode) and st.st_uid==owner and st.st_nlink==0
                   and target=="/memfd:reviewed-core-activation (deleted)"
                   and 0 < st.st_size <= _MAX and fcntl.fcntl(fd,fcntl.F_GET_SEALS)&_SEALS==_SEALS,
                   "foreign, writable, unsealed or oversized activation fd")
    raw=os.pread(fd,st.st_size+1,0)
    provider._need(len(raw)==st.st_size,"truncated activation fd")
    value=json.loads(raw)
    provider._need(type(value) is dict and set(value)=={"kind","version","pins","activation"}
                   and value["kind"]=="sealed-private-worker-readback" and type(value["version"]) is int
                   and value["version"]==1 and raw==claim.raw(value)
                   and type(value["pins"]) is dict and type(value["activation"]) is str,
                   "unrecognized private worker packet")
    pins=provider.DetachedProviderPins(**value["pins"])
    activation=value["activation"].encode("utf8")
    provider._need(pins.request_sha256==expected_request and raw==_payload(pins,activation),
                   "activation or detached pins do not match authenticated exact request")
    return pins,activation


def receive_reviewed_activation(channel, authority_fd, *, expected_request):
    """Verify same root parent peer before opening the exact root-created memfd."""
    provider._need(os.geteuid()!=0 and authority_fd!=channel.fileno(),
                   "reduced worker and distinct private activation fd required")
    provenance.require_root_channel(os.dup(channel.fileno()))
    return _read(authority_fd,expected_request,owner=0)
