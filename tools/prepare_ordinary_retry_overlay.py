"""Build a non-installable review overlay. Inputs are read-only source checkouts."""

from pathlib import Path
from hashlib import sha256
import fcntl
import io
import json
import os
import tarfile
import sys

if len(sys.argv) != 4:
    raise SystemExit("usage: prepare_ordinary_retry_overlay.py BASE_TREE REVIEW_TREE NEW_TAR")
tree, review, path = map(Path, sys.argv[1:])
def digest(raw):
    return sha256(raw).hexdigest()
pins = {
    "tools/strix_pilot.py": "00fcee5f52657a0b6f04a91089f2b7e93c751c5cd59fe3e98f3050ca7acc2e1c",
    "tools/runner_fleet/state.py": "9f0f0d2b1aaaab0f208af1bd89a0a286d8ec648c28522eb057b8fb8932720059",
    "tools/runner_fleet/backend.py": "3bb663c47729e3da4d1afbdc0736cf0ee4976a172245d30ffa3400109daa9931",
}
for name, pin in pins.items():
    if not digest((tree/name).read_bytes()) == pin:
        raise ValueError("deployed base differs")
worker_path = tree / "tools/strix_pilot.py"
worker = worker_path.read_text()
before = 'def reserve_direct_job(state, job, details, reservation, image_receipt=None):\n'
if worker.count(before) != 1:
    raise ValueError("deployed ordinary source seam drift")
source = (review / "tools/strix_pilot.py").read_text()
start = source.index("    if ordinary_retry is not None:", source.index("def reserve_direct_job("))
end = source.index("    if image_receipt is not None:", start)
declaration = ("def reserve_direct_job(state, job, details, reservation, image_receipt=None, *,\n"
               "                       ordinary_retry=None, custody_proof=None):\n")
worker = worker.replace(before, declaration)
where = worker.index("    if image_receipt is not None:", worker.index("def reserve_direct_job("))
worker = (worker[:where] + source[start:end] + "    if custody_proof is not None:\n"
         + "        raise TypeError(\"the original ordinary route does not accept custody proofs\")\n"
         + worker[where:])
names = [
    "core_retry_evidence.py", "core_retry_gate_v1.py", "core_retry_hooks_v1.py",
    "core_retry_observer_v1.py", "core_retry_registration_v1.py", "core_retry_native_v1.py",
    "ORDINARY_CORE_RETRY_V1.md",
]
tests = ["test_core_retry_evidence.py", "test_core_retry_gate_v1.py", "test_core_retry_observer_v1.py",
         "test_core_retry_registration_v1.py"]
package_names = ["tools/strix_pilot.py", "tools/runner_fleet/state.py"]
for name in ["tools/runner_fleet/state.py",
             *["tools/core_custody_epoch4/" + name for name in names],
             *["tests/" + name for name in tests]]:
    if name not in package_names:
        package_names.append(name)

content = {name: (review/name).read_bytes() for name in package_names if name != "tools/strix_pilot.py"}
content["tools/strix_pilot.py"] = worker.encode()
manifest = {
    "type": "inert-ordinary-strix-retry-source-overlay-v1",
    "execution_authority": False, "installable": False,
    "base_commit": "b155cfb035236cdc308e268c52ed97c0f4b0e304",
    "review_commit": "31887715e01d73c95df89f66d75cb1984814a0c5",
    "activation_files": 0, "source_inputs": pins,
    "leaves": {name: digest(data) for name, data in content.items()},
}
content["REVIEW_MANIFEST.json"] = json.dumps(manifest, sort_keys=True, indent=2).encode()+b"\n"

def archive():
    buf=io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as f:
        for name, data in sorted(content.items()):
            n=tarfile.TarInfo(name)
            n.uid=n.gid=n.mtime=0
            n.mode=0o444
            n.size=len(data)
            f.addfile(n, io.BytesIO(data))
    return buf.getvalue()

packed=archive()
if packed != archive() or digest(packed) != "e67e3c126f7a6cac8dc6ff8dcf254ba7eeb3cff273dfb3b5cd45e9f7a64f8a95":
    raise ValueError("archive not reproducible")
with path.open("xb") as stream:
    stream.write(packed)
    stream.flush()
    os.fchmod(stream.fileno(), 0o444)
    os.fsync(stream.fileno())
# Independently read the written envelope through a sealed, content-addressed
# scratch memfd. No parent credentials, scope grant, or install semantics.
fd = os.memfd_create("ordinary-retry-inert-overlay", os.MFD_CLOEXEC|os.MFD_ALLOW_SEALING)
try:
    assert_size = os.write(fd, path.read_bytes())
    if assert_size != len(packed):
        raise ValueError("short memfd write")
    seals = fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_WRITE | fcntl.F_SEAL_SEAL
    fcntl.fcntl(fd, fcntl.F_ADD_SEALS, seals)
    if fcntl.fcntl(fd, fcntl.F_GET_SEALS) != seals:
        raise ValueError("memfd not sealed")
    try:
        os.pwrite(fd, b"X", 0)
    except PermissionError:
        pass
    else:
        raise ValueError("sealed scratch envelope accepted a write")
    reread=os.pread(fd, len(packed)+1, 0)
    with tarfile.open(fileobj=io.BytesIO(reread), mode="r:") as f:
        actual = f.getmembers()
        if sorted(n.name for n in actual) != sorted(content) or any(not n.isfile() for n in actual):
            raise ValueError("unexpected envelope leaf")
        for leaf in actual:
            if digest(f.extractfile(leaf).read()) != digest(content[leaf.name]):
                raise ValueError("envelope leaf changed")
    print("OVERLAY", len(reread), digest(reread), "leaves", len(actual), "sealed scratch readback")
    print("MANIFEST", digest(content["REVIEW_MANIFEST.json"]))
finally:
    os.close(fd)
