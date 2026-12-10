"""Read back one root-sealed direct guest archive. Never exposes log content."""
import fcntl
import hashlib
import json
import os
import re
import stat
import struct
import sys

ROOT = "/var/lib/runspindle-fleet/retained"
IMMUTABLE = 0x10
ACL = {"system.posix_acl_access", "system.posix_acl_default"}
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

def require(ok, message):
    if not ok:
        raise ValueError(message)

def read_receipt(resource, base=ROOT):
    require(re.fullmatch(r"[0-9a-f]{32}", resource) is not None, "invalid archive identity")
    parent = os.open(base, DIR_FLAGS)
    try:
        p = os.fstat(parent)
        require(p.st_uid == 0 and stat.S_IMODE(p.st_mode) == 0o711
                and not ACL.intersection(os.listxattr(parent)), "invalid retention parent")
        archive = os.open(resource, DIR_FLAGS, dir_fd=parent)
        try:
            a = os.fstat(archive)
            require(a.st_uid == 0 and a.st_dev == p.st_dev and stat.S_IMODE(a.st_mode) == 0o500
                    and not ACL.intersection(os.listxattr(archive)), "invalid sealed archive")
            names = sorted(os.listdir(archive))
            require(names in ([], ["serial.log"]), "unexpected sealed archive contents")
            serial = None
            if names:
                f = os.open("serial.log", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                            dir_fd=archive)
                with os.fdopen(f, "rb") as stream:
                    s = os.fstat(f)
                    require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1
                            and s.st_dev == a.st_dev and stat.S_IMODE(s.st_mode) == 0o400
                            and not ACL.intersection(os.listxattr(f)), "invalid sealed serial file")
                    flags = struct.unpack("I", fcntl.ioctl(f, 0x80086601, struct.pack("I", 0)))[0]
                    require(flags & IMMUTABLE != 0, "sealed log is not immutable")
                    serial = {"identity": [s.st_dev, s.st_ino, s.st_size],
                              "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
            return {"resource": resource, "serial": serial}
        finally:
            os.close(archive)
    finally:
        os.close(parent)

if __name__ == "__main__":
    if os.geteuid() != 0 or len(sys.argv) != 2:
        raise SystemExit("requires one root-scoped archive identity")
    try:
        print(json.dumps(read_receipt(sys.argv[1])))
    except (OSError, ValueError):
        raise SystemExit("sealed archive verification failed")
