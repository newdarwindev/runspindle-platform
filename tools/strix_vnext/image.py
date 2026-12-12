"""Offline Debian amd64 kernel + deterministic RAM root. No download or installation."""
import hashlib
import io
import json
import lzma
import os
import stat
import subprocess
import tarfile
from email.utils import parsedate_to_datetime
from pathlib import Path

KERNEL = "6.12.118+deb13-cloud-amd64"
# Codename, binary package, version, repository path, bytes, SHA256, guest payload.
INPUTS = (
    ("trixie-security", "linux-image-" + KERNEL, "6.12.118-1",
     "pool/updates/main/l/linux-signed-amd64/linux-image-" + KERNEL + "_6.12.118-1_amd64.deb",
     34699820, "07f23ba1de88377d700e1e2f5b2ee495ff89b0d0bb73fdbd3eac8f6b27609b9a",
     ("./boot/vmlinuz-" + KERNEL,)),
    ("trixie", "busybox-static", "1:1.37.0-6+b9",
     "pool/main/b/busybox/busybox-static_1.37.0-6+b9_amd64.deb",
     955316, "598a3fd92bdafc34cd81196b2952ad36e910e47a4ecf162f8ce5e8e262598e53",
     ("./usr/bin/busybox", "./bin/busybox")),
)
INDEX = "main/binary-amd64/Packages.xz"


def need(ok, why):
    if not ok:
        raise ValueError(why)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


def read(path, limit):
    need(path.resolve(strict=True) == path, "aliased input")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        st = os.fstat(stream.fileno())
        need(stat.S_ISREG(st.st_mode) and 0 < st.st_size <= limit, "bad input size or type")
        data = stream.read(limit + 1)
        need(len(data) == st.st_size, "input changed")
        return data


def verify_release(raw, suite):
    primary = (b"5E04A1E3223A19A20706E20F9904613D4CCE68C6" if suite == "trixie-security"
               else b"04B54C3CDCA79751B16BC6B5225629DF75B188BD")
    # Verify all signatures with existing distro trust, then require the suite signer.
    result = subprocess.run(["/usr/bin/gpgv", "--keyring", "/usr/share/keyrings/debian-archive-keyring.gpg",
                             "--status-fd", "2", "--output", "-", "-"],
                            input=raw, capture_output=True, env={"LC_ALL": "C"},
                            check=True, timeout=20)
    need(any(line.startswith(b"[GNUPG:] VALIDSIG ") and line.split()[-1] == primary
             for line in result.stderr.splitlines()), "wrong archive signer")
    return result.stdout


def fields(raw):
    result = {}
    for line in raw.splitlines():
        if not line.startswith((" ", "\t")):
            key, sep, value = line.partition(":")
            need(sep and key not in result, "ambiguous metadata")
            result[key] = value.strip()
    return result


def index_bytes(release, suite, compressed, now):
    text = release.decode()
    info = fields(text)
    need(info["Codename"] == suite and "amd64" in info["Architectures"].split(),
         "wrong distribution")
    issued = parsedate_to_datetime(info["Date"]).timestamp()
    need(issued <= now <= issued + 120 * 86400, "stale or future distribution")
    if "Valid-Until" in info or suite == "trixie-security":
        need(now < parsedate_to_datetime(info["Valid-Until"]).timestamp(), "expired release")
    section = text.split("\nSHA256:\n")
    need(len(section) == 2, "missing digest inventory")
    rows = []
    for line in section[1].splitlines():
        if not line.startswith(" "):
            break
        digest, size, name = line.split()
        if name == INDEX:
            rows.append((digest, int(size)))
    need(rows == [(sha(compressed), len(compressed))], "index digest mismatch")
    decoder = lzma.LZMADecompressor(memlimit=128 << 20)
    data = decoder.decompress(compressed, max_length=256 << 20)
    need(decoder.eof and not decoder.unused_data, "oversized or trailing index")
    return data


def verify_package(pin, data, package):
    suite, name, version, filename, size, digest, _ = pin
    need(len(package) == size and sha(package) == digest, "unreviewed package")
    prefix = b"Package: " + name.encode() + b"\n"
    records = [fields(block.decode()) for block in data.split(b"\n\n") if block.startswith(prefix)]
    required = dict(Package=name, Version=version, Architecture="amd64", Filename=filename,
                    Size=str(size), SHA256=digest)
    need(len(records) == 1 and required.items() <= records[0].items(), "wrong package record")


def payload(pin, package):
    raw = subprocess.run(["/usr/bin/dpkg-deb", "--fsys-tarfile", "-"], env={"LC_ALL": "C"},
                         input=package, capture_output=True, check=True, timeout=60).stdout
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        hits = [m for m in archive if m.name in pin[-1]]
        need(len(hits) == 1 and hits[0].isreg() and 0 < hits[0].size <= 32 << 20, "bad payload")
        return archive.extractfile(hits[0]).read()


INIT = b"""#!/bin/busybox sh
set -eu
b=/bin/busybox
$b mount -t proc proc /proc
$b mount -t sysfs sysfs /sys
set -- /sys/class/net/*
[ "$#" = 1 ] && [ "$1" = /sys/class/net/lo ] || exit 1
read -r line < /proc/cmdline
id=
for arg in $line; do
    case "$arg" in strix_id=*) id=${arg#strix_id=} ;; esac
done
[ "${#id}" = 32 ]
printf 'synthetic-v1:%s' "$id" > /work/probe
sum=$($b sha256sum /work/probe)
printf 'STRIX1 %s %s lo\\n' "$id" "${sum%% *}"
$b poweroff -f
"""


def ramfs(busybox):
    """Linux newc with fixed inode order, zero uid/gid/mtime and no host metadata."""
    output = bytearray()
    entries = [(d, 0o40755, b"") for d in ("bin", "dev", "proc", "sys", "work")]
    entries += [("dev/console", 0o20600, b""), ("bin/busybox", 0o100755, busybox),
                ("init", 0o100755, INIT), ("TRAILER!!!", 0, b"")]
    for ino, (name, mode, data) in enumerate(entries, 1):
        major, minor = (5, 1) if name == "dev/console" else (0, 0)
        header = (ino, mode, 0, 0, 2 if stat.S_ISDIR(mode) else 1, 0, len(data),
                  0, 0, major, minor, len(name) + 1, 0)
        output.extend(b"070701" + b"".join(b"%08x" % v for v in header))
        for blob in (name.encode() + b"\0", data):
            output.extend(blob)
            output.extend(bytes(-len(output) % 4))
    output.extend(bytes(-len(output) % 512))
    return bytes(output)


def build(root, now):
    """Caller supplies a verified private workspace and trusted UTC seconds."""
    need(os.geteuid() != 0 and root.resolve(strict=True) == root and root.is_dir()
         and root.stat().st_uid == os.geteuid() and not root.stat().st_mode & 0o077,
         "private non-root input directory required")
    outputs, proof = [], {}
    for pin in INPUTS:
        suite = pin[0]
        folder = root / suite
        raw = read(folder / "InRelease", 4 << 20)
        index = read(folder / "Packages.xz", 32 << 20)
        package = read(folder / Path(pin[3]).name, pin[4])
        data = index_bytes(verify_release(raw, suite), suite, index, now)
        verify_package(pin, data, package)
        outputs.append(payload(pin, package))
        proof[suite] = [sha(raw), sha(index), sha(package)]
    kernel, box = outputs
    initrd = ramfs(box)
    manifest = dict(version=1, arch="amd64", sources=proof, recipe=sha(Path(__file__).read_bytes()),
                    kernel=sha(kernel), initrd=sha(initrd))
    return kernel, initrd, canonical(manifest)
