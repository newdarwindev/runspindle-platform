"""Separately packaged first-quality worker entry: no interactive or default lane."""
import json
import os
import socket
import stat
import struct
import sys


def _reject():
    raise ValueError("standalone worker requires three exact inherited descriptors and reviewed root parent")


def main():
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and os.geteuid()!=0):
        _reject()
    if len(sys.argv)!=4 or not all(x.isascii() and x.isdecimal() for x in sys.argv[1:]):
        _reject()
    channel_fd,closure_fd,authority_fd=map(int,sys.argv[1:])
    if min(channel_fd,closure_fd,authority_fd)<3 or len({channel_fd,closure_fd,authority_fd})!=3:
        _reject()
    with socket.socket(fileno=channel_fd) as channel:
        peer=struct.unpack("3i",channel.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
        if peer[0]!=os.getppid() or peer[1]!=0:
            _reject()
        root=os.readlink(f"/proc/self/fd/{closure_fd}")
        info=os.fstat(closure_fd)
        if not (os.path.isabs(root) and os.path.realpath(root)==root
                and os.path.realpath(__file__)==os.path.join(root,"worker_entry.py")
                and stat.S_ISDIR(info.st_mode) and info.st_uid==0 and stat.S_IMODE(info.st_mode)==0o555):
            _reject()
        sys.path.insert(0,root)  # root separately verified this entire closed source tree
        from tools import core_successor_runtime_bootstrap as startup
        raw=sys.stdin.buffer.read(65537)
        if not 0 < len(raw) <= 65536:
            _reject()
        return startup.run_closed(channel,closure_fd,authority_fd,raw)


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (OSError,ValueError,TypeError,KeyError) as error:
        # Never print private scope, path, activation, credential or request bytes.
        sys.stderr.write("Reviewed Core successor worker refused before verified completion ("+type(error).__name__+")\n")
        raise SystemExit(2) from None
