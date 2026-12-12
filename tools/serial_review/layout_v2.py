"""Reproducible offline source build and replay, with no installation command."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build
import support_seams_v2 as seams
from build import require, sha, put

ROOT = HERE.parents[1]
INPUTS = Path("/tmp/strix-integrated-review.N9MjT9aV")
BASE = "7c6609d5a700aeabbf84495c3efdadb2c983857a"
REVIEW = ROOT / "docs/core-serial-review/layout-v2.json"
PINS = {**build.PINS, "verifier": build.VERIFIER_PIN, "v2": BASE}
SUPPORT = {
    "state": "a92832f4eb57be8dc224c272106efd1c613d66aa2c2066e2b9df65f436b83bdf",
    "backend": "92df01b513e3a53341129d980538331cd0d84f79f9541b3dbe5aa99306c5b5a2",
    "single_probe": "9f199507bc8404838855e3088e64abe6fd17de209530df218d97299e3c52122a",
}
WORKER = "service/" + build.WORKER
STATE = "support/" + build.STATE
LAUNCHER = "service/tools/strix_ordinary/launcher.py"
MODULES = "tools/core_custody_epoch4/"


def git(role, *args):
    root = ROOT if role == "v2" else INPUTS / role
    require(root.resolve(strict=True) == root, "aliased input")
    return subprocess.check_output(["git", "--no-replace-objects", "-C", root, *args])


def blob(role, name):
    return git(role, "cat-file", "blob", PINS[role] + ":" + name)


def prior(role):
    path = INPUTS / "normal" / (role + ".tar")
    require(path.resolve(strict=True) == path, "aliased archive")
    raw = path.read_bytes()
    require(sha(raw) == build.LOCK[role], "unverified input archive")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        files = {m.name: tar.extractfile(m).read() for m in tar}
    require(build.archive({k: v for k, v in files.items() if k != "manifest.json"}, role)[0] == raw,
            "archive inventory mismatch")
    return raw, files


def construct():
    for role in ("service", "support", "normalization", "core", "verifier"):
        require(git(role, "rev-parse", "HEAD").decode().strip() == PINS[role], "revision drift")
    rollback, base = prior("rollback")
    candidate, v1 = prior("candidate")
    for name, raw in base.items():
        if name.startswith(("service/tools/runner_fleet/", "support/")) or name == WORKER:
            role, path = name.split("/", 1)
            require(blob(role, path) == raw, "Git source mismatch: " + name)
        if name not in ("manifest.json", WORKER, STATE, LAUNCHER):
            require(v1[name] == raw, "unexpected V1 change: " + name)
    for module, expected in SUPPORT.items():
        require(sha(base[f"support/tools/runner_fleet/{module}.py"]) == expected, "support pin")
    require(build.retry_state(base[STATE]) == v1[STATE], "V1 State delta")
    normalized = blob("normalization", build.WORKER)
    def seam(raw):
        return raw[raw.index(b"def reserve_direct_job("):raw.index(b"def create_direct_guest(")]
    require(build.replace_once(normalized, seam(base[WORKER]), seam(v1[WORKER])) == v1[WORKER],
            "normalized worker delta")
    require(v1["service/" + build.OBSERVER] == blob("verifier", build.OBSERVER), "observer pin")
    inputs = {name: blob("core", name) for name in build.CORE}
    for name, raw in inputs.items():
        require(build.blob_id(raw) == build.CORE[name], "Core blob drift")
    files = {k: v for k, v in v1.items() if k != "manifest.json"}
    files[STATE] = seams.state(v1[STATE])
    files[WORKER] = seams.worker(v1[WORKER])
    files[LAUNCHER] = seams.launcher(v1[LAUNCHER], sha(v1[WORKER]), sha(files[WORKER]))
    for leaf in ("core_retry_signatures_v2.py", "core_retry_v2.py"):
        source = blob("v2", MODULES + leaf)
        files["service/" + MODULES + leaf] = seams.registration(source) if leaf == "core_retry_v2.py" else source
    inventory = dict(role="ordinary-layout-v2", execution_authority=False, installable=False,
                     request="strix-core-exact-support-integration-20261212T0715Z",
                     sources=PINS, prior_archives=build.LOCK, support_inputs=SUPPORT,
                     core_blobs=build.CORE, cryptography="49.0.0",
                     leaves={name: sha(raw) for name, raw in files.items()})
    files["manifest.json"] = (json.dumps(inventory, indent=2, sort_keys=True)+"\n").encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, raw in sorted(files.items()):
            member = tarfile.TarInfo(name)
            member.size, member.mode = len(raw), 0o444
            tar.addfile(member, io.BytesIO(raw))
    data = buf.getvalue()
    report = inventory | dict(bytes=len(data), archive_sha256=sha(data),
                              manifest_sha256=sha(files["manifest.json"]))
    return {"v2": data, "rollback": rollback, "candidate": candidate}, inputs, report


def verify():
    archives, inputs, report = construct()
    require((archives, inputs, report) == construct(), "non-deterministic release")
    require(REVIEW.read_bytes() == (json.dumps(report, indent=2, sort_keys=True)+"\n").encode(),
            "detached inventory mismatch")
    print(report["archive_sha256"], report["manifest_sha256"], flush=True)
    for role, mode in (("candidate", "legacy"), ("v2", "legacy"), ("v2", "signed")):
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            root = Path(tmp)
            for name, raw in inputs.items():
                put(root / "inputs", name, raw)
            replay(root, role, mode, archives[role])
            if mode == "signed":
                # Separate source tree and interpreter, same disposable cohort ledger.
                replay(root, "rollback", "legacy", archives["rollback"])
    return archives


def replay(root, role, mode, data):
    put(root, role+".tar", data)
    pins = {**build.LOCK, "v2": json.loads(REVIEW.read_bytes())["archive_sha256"]}
    require(sha(data) == pins[role], "archive changed")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        expected = {m.name: tar.extractfile(m).read() for m in tar}
    for name, raw in expected.items():
        put(root / role, name, raw)
    build.readback(root / role, expected)
    if role != "rollback" and mode == "legacy":
        for test in ("evidence", "gate_v1", "registration_v1", "observer_v1"):
            name = "tests/test_core_retry_" + test + ".py"
            put(root, name, blob("verifier" if test == "observer_v1" else "v2", name))
    print("replay", role, mode, "optimization", sys.flags.optimize, flush=True)
    subprocess.run([sys.executable, "-IB", *(["-O"] if sys.flags.optimize else []),
                    HERE / "layout_replay_v2.py", role, mode], cwd=root, check=True,
                   env={"TMPDIR": str(root), "HOME": str(root), "PATH": "/usr/bin:/bin"})
    build.readback(root / role, expected)


def retain(archives):
    root = ROOT / ".verification" / "ordinary-layout-v2"
    require(root.resolve() == root, "aliased output")
    files = {"ordinary-v2.tar": archives["v2"], "rollback.tar": archives["rollback"],
             "layout-v2.json": REVIEW.read_bytes()}
    if not root.exists():
        root.mkdir(mode=0o700, parents=True)
        for name, data in files.items():
            put(root, name, data)
    build.readback(root, files)


if __name__ == "__main__":
    require(sys.argv[1:] in ([], ["--retain"]), "expected no arguments or --retain")
    archives = verify()
    if sys.argv[1:]:
        retain(archives)
