"""Reconstruct two inert source archives from pinned Git objects. No installation."""
import hashlib
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
PINS = dict(
    review="3dd78ad7b671d8f0965cf6878928ec0b65acef83",
    service="b155cfb035236cdc308e268c52ed97c0f4b0e304",
    support="ca221100fa41117f9d8e1b98b05acef885b0e7ff",
    normalization="f885069c62962a741e140a3704759918deefa446",
    core="8fd353625fb7724ae0aadd4b6ff16a36b4b3c898",
)
VERIFIER_PIN = "7251f52ab44e11c62938e00b5041e2a7cff7405d"
OBSERVER = "tools/core_custody_epoch4/core_retry_observer_v1.py"
OBSERVER_BASE_SHA = "17455ee7bfee67df1d85fe36a12772a132874010e5b1143867320368dcbb09e4"
OBSERVER_TEST = "tests/test_core_retry_observer_v1.py"
WORKER = "tools/strix_pilot.py"
STATE = "tools/runner_fleet/state.py"
MODULES = {
    "service": """__init__ backend retention host_helper storage_identity exact_smoke
        direct_routing ephemeral_registration preparation_hold github_jobs job_image_pin state memory""",
    "support": """__init__ backend retention host_helper single_probe candidate offline_probe
        state image_maintenance ordinary_generation manager memory model identity quality proxy
        build_image service archive_overlays stage_image""",
}
CORE = {
    ".github/workflows/validation.yml": "744358f5cf2653f7bb39d38323b9331271967e7d",
    "validation-partitions.json": "5adb7a992f9d10dbc836f5af6c15e6db4a40173c",
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def blob_id(raw):
    return hashlib.sha1(f"blob {len(raw)}\0".encode()+raw, usedforsecurity=False).hexdigest()


def require(value, reason):
    if not value:
        raise ValueError(reason)


def source(root, role, name):
    revision = VERIFIER_PIN if role == "verifier" else PINS[role]
    raw = subprocess.check_output(["git", "--no-replace-objects", "-C", root,
                                   "cat-file", "blob", f"{revision}:{name}"])
    path = root / name
    require(path.resolve() == path and stat.S_ISREG(path.lstat().st_mode)
            and path.read_bytes() == raw, f"source differs: {role}/{name}")
    return raw


def put(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)
    path.chmod(0o444)


def reviewed_overlay(service, review, scratch):
    recipe = "tools/prepare_ordinary_retry_overlay.py"
    put(scratch, recipe, source(review, "review", recipe))
    path = scratch / "review.tar"
    subprocess.run([sys.executable, "-IB", scratch / recipe, service, review, path], check=True)
    require(sha(path.read_bytes()) == "e67e3c126f7a6cac8dc6ff8dcf254ba7eeb3cff273dfb3b5cd45e9f7a64f8a95",
            "wrong review overlay")
    with tarfile.open(path) as archive:
        return {m.name: archive.extractfile(m).read() for m in archive}


def replace_once(text, old, new):
    require(text.count(old) == 1, "source seam changed")
    return text.replace(old, new)


def retry_state(raw):
    # Support already owns the shared lock around BEGIN IMMEDIATE. Do not
    # nest the overlay's additional custody_context or drop image_reference.
    text = replace_once(raw.decode(), "        binding: dict[str, Any] | None = None,",
                        """        binding: dict[str, Any] | None = None,
        *,
        ordinary_retry: Any = None,
        ordinary_retry_proof: Any = None,""")
    text = replace_once(text, "        with self.transaction():\n            # Capture identity",
                        """        if ordinary_retry is not None or ordinary_retry_proof is not None:
            from tools.core_custody_epoch4.core_retry_registration_v1 import RetryRegistration
            from tools.core_custody_epoch4.core_retry_gate_v1 import WorkerProof

            if (type(ordinary_retry) is not RetryRegistration
                    or type(ordinary_retry_proof) is not WorkerProof
                    or type(capacity) is not int or capacity != 2 or binding is not None
                    or self.image_maintenance is None or self.image_maintenance_mode != "shared"):
                raise SchemaRejected("unreviewed ordinary retry reservation or capacity")
        with self.transaction():
            # Capture identity""")
    text = replace_once(text, "            occupied = self.active()", """            retry_record = (
                ordinary_retry.reservation(self, job, details, ordinary_retry_proof)
                if ordinary_retry is not None else None
            )
            occupied = self.active()""")
    return replace_once(text, '            if image_reference is not None:\n                record_details',
                        """            if retry_record is not None:
                record_details["ordinary_core_retry_v1"] = retry_record
            if image_reference is not None:
                record_details""").encode()


def archive(files, role):
    sources = PINS | {"verifier": VERIFIER_PIN} if role == "candidate" else PINS
    manifest = dict(role=role, execution_authority=False, installable=False,
                    sources=sources, leaves={k: sha(v) for k, v in files.items()})
    content = files | {"manifest.json": json.dumps(manifest, sort_keys=True, indent=2).encode()+b"\n"}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as out:
        for name, raw in sorted(content.items()):
            member = tarfile.TarInfo(name)
            member.mode, member.size = 0o444, len(raw)
            out.addfile(member, io.BytesIO(raw))
    return buf.getvalue(), content


def readback(root, expected):
    require(root.resolve() == root and root.is_dir(), "aliased source root")
    found = set()
    dirs = {p for name in expected for p in Path(name).parents}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode) and relative in dirs:
            continue
        name = str(relative)
        require(name in expected and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o444 and path.read_bytes() == expected[name],
                f"unexpected source: {name}")
        found.add(name)
    require(found == set(expected), "partial release")


def unpack(data, role, root):
    require(sha(data) == LOCK[role], "archive differs from detached source pin")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        files = {m.name: tar.extractfile(m).read() for m in tar}
    for name, raw in files.items():
        put(root, name, raw)
    readback(root, files)
    return files


def build(service, support, normalization, core, verifier, out):
    review = HERE.parents[1]
    for role, tree in (("service", service), ("support", support),
                       ("normalization", normalization), ("core", core), ("verifier", verifier)):
        revision = subprocess.check_output(["git", "-C", tree, "rev-parse", "HEAD"], text=True).strip()
        expected = VERIFIER_PIN if role == "verifier" else PINS[role]
        require(revision == expected, f"wrong {role} checkout")
    base = {"service/"+WORKER: source(service, "service", WORKER)}
    for role, tree in (("service", service), ("support", support)):
        for module in MODULES[role].split():
            path = f"tools/runner_fleet/{module}.py"
            base[role+"/"+path] = source(tree, role, path)
    base["support/tools/fleet.py"] = source(support, "support", "tools/fleet.py")
    for module in ("image_maintenance", "ordinary_generation"):
        base["installed/"+module+".py"] = base[f"support/tools/runner_fleet/{module}.py"]
    for module in ("__init__", "launcher", "ordinary_serial", "ordinary_archive_receipt",
                   "ordinary_archive_wire"):
        path = f"tools/strix_ordinary/{module}.py"
        base["service/"+path] = source(review, "review", path)
    companion = "tests/test_strix_ordinary_companion.py"
    put(out, companion, source(review, "review", companion))
    for name, blob in CORE.items():
        raw = source(core, "core", name)
        require(blob_id(raw) == blob, "Core drift")
        put(out / "inputs", name, raw)
    with tempfile.TemporaryDirectory() as tmp:
        overlay = reviewed_overlay(service, review, Path(tmp))
    candidate = base.copy()
    worker = source(normalization, "normalization", WORKER)
    def seam(data):
        return data[data.index(b"def reserve_direct_job("):data.index(b"def create_direct_guest(")]
    candidate["service/"+WORKER] = replace_once(worker, seam(base["service/"+WORKER]), seam(overlay[WORKER]))
    launcher = "service/tools/strix_ordinary/launcher.py"
    candidate[launcher] = replace_once(base[launcher], sha(base["service/"+WORKER]).encode(),
                                       sha(candidate["service/"+WORKER]).encode())
    candidate["support/"+STATE] = retry_state(base["support/"+STATE])
    for name, data in overlay.items():
        if name.startswith("tools/core_custody_epoch4/") and name.endswith(".py"):
            candidate["service/"+name] = data
        elif name.startswith("tests/") and name != OBSERVER_TEST:
            put(out, name, data)
    require(sha(candidate[f"service/{OBSERVER}"]) == OBSERVER_BASE_SHA, "base observer drift")
    require(OBSERVER_TEST in overlay, "missing base observer tests")
    candidate[f"service/{OBSERVER}"] = source(verifier, "verifier", OBSERVER)
    put(out, OBSERVER_TEST, source(verifier, "verifier", OBSERVER_TEST))
    auth = "tests/test_strix_ordinary_core_auth_image.py"
    put(out, auth, source(normalization, "normalization", auth))
    put(out, "tests/test_fleet_state.py", source(support, "support", "tests/test_fleet_state.py"))
    for role, files in (("rollback", base), ("candidate", candidate)):
        data, expected = archive(files, role)
        print(role, len(files), len(data), sha(data), sha(expected["manifest.json"]))
        require(data == archive(files, role)[0], "non-deterministic archive")
        put(out, role+".tar", data)
        unpack((out / (role+".tar")).read_bytes(), role, out / role)
        readback(out / role, expected)


LOCK = {
    "rollback": "07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df",
    "candidate": "06feb6a6ea53d1ef4f2aafdf4e8018fe363f4d9cabae465619954e3368a6d139",
}
if __name__ == "__main__":
    build(*(Path(p).resolve() for p in sys.argv[1:]))
