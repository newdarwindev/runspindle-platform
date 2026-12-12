"""Offline successor Git object, paired dispatcher and write-once generation review."""
import argparse
import ast
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import layout_v2 as prior
from build import put, readback, replace_once, require, sha

PARENT = "15d9e4c33297270a62c59a6372996da359eb93a7"
SUPPORT = prior.PINS["support"]
REQUEST = "DOT-STRIX-20261212T0837Z-RELEASE-HANDOFF"
REVIEW = prior.REVIEW.with_name("handoff-v2.json")
STATE = prior.build.STATE
REF = "refs/heads/offline-ordinary-v2"
WORKER, LAUNCHER = prior.WORKER, prior.LAUNCHER


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def environment(root):
    return dict(HOME=str(root), TMPDIR=str(root), PATH="/usr/bin:/bin",
                GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")


def support_revision(root, state):
    """Use only the exact parent snapshot. No remote, user config, hooks or shared writes."""
    repo = root / "successor"
    repo.mkdir()
    env = environment(root)
    for key in ("AUTHOR", "COMMITTER"):
        env.update({f"GIT_{key}_NAME": "Strix offline review",
                    f"GIT_{key}_EMAIL": "fixture@example.invalid",
                    f"GIT_{key}_DATE": "1797064620 +0000"})

    def git(*args, data=b"", directory=repo):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", directory,
                                        "-c", "pack.threads=1", *args], input=data, env=env, umask=0o077)

    git("init", "-q", "--template=", "--object-format=sha1")
    # Copy the tree needed for a real clean status check, without ancestor history.
    ids = [SUPPORT.encode(), prior.git("support", "rev-parse", SUPPORT+"^{tree}").strip()]
    for entry in prior.git("support", "ls-tree", "-rt", SUPPORT).splitlines():
        mode, kind, oid = entry.split(b"\t", 1)[0].split()
        require((mode, kind) in ((b"100644", b"blob"), (b"040000", b"tree")), "unsafe base entry")
        ids.append(oid)
    packed = subprocess.check_output(
        ["git", "--no-replace-objects", "-C", prior.INPUTS / "support", "pack-objects", "--stdout"],
        input=b"\n".join(sorted(set(ids)))+b"\n", env=env)
    git("index-pack", "--stdin", data=packed)
    (repo / ".git/shallow").write_text(SUPPORT+"\n")
    git("read-tree", SUPPORT)
    oid = git("hash-object", "-w", "--stdin", data=state).decode().strip()
    git("update-index", "--cacheinfo", "100644", oid, STATE)
    tree = git("write-tree").decode().strip()
    revision = git("commit-tree", tree, "-p", SUPPORT,
                   data=b"Bind ordinary V2 to the existing serial custody transaction (offline review)\n").decode().strip()
    git("update-ref", REF, revision)
    git("symbolic-ref", "HEAD", REF)
    git("checkout-index", "-a")
    require(git("rev-parse", "HEAD").decode().strip() == revision
            and git("status", "--porcelain") == b""
            and git("diff", "--name-only", SUPPORT, revision) == (STATE+"\n").encode()
            and (repo / STATE).read_bytes() == state, "support checkout mismatch")
    patch = git("diff", "--full-index", "--no-ext-diff", SUPPORT, revision)
    bundle = root / "support.bundle"
    git("bundle", "create", "--version=2", bundle, REF, "^"+SUPPORT)
    require(git("bundle", "list-heads", bundle).decode() == f"{revision} {REF}\n", "bundle head")
    # Replay the delta against another repository holding only the parent.
    restored = root / "restored"
    restored.mkdir()
    git("init", "-q", "--template=", "--object-format=sha1", directory=restored)
    git("index-pack", "--stdin", data=packed, directory=restored)
    (restored / ".git/shallow").write_text(SUPPORT+"\n")
    git("update-ref", "refs/heads/base", SUPPORT, directory=restored)
    git("bundle", "verify", bundle, directory=restored)
    git("bundle", "unbundle", bundle, directory=restored)
    require(git("rev-parse", revision+"^{tree}", directory=restored).decode().strip() == tree
            and git("show", revision+":"+STATE, directory=restored) == state,
            "support delta does not restore the reviewed State")
    return revision, tree, patch, bundle.read_bytes()


def unpack(data):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        return {m.name: tar.extractfile(m).read() for m in tar}


def inventory(files):
    # Read the literal source participant table without executing the input tree.
    path = "support/tools/runner_fleet/"
    nodes = ast.parse(files[path+"image_maintenance.py"]).body
    table, = [ast.literal_eval(n.value) for n in nodes if isinstance(n, ast.Assign)
              and getattr(n.targets[0], "id", "") == "SOURCE_PARTICIPANTS"]
    sources = {k: sha(files["support/tools/fleet.py" if name == "../fleet.py" else path+name])
               for k, name in table.items()}
    sources["dispatcher"] = sha(files[WORKER])
    return dict(source_participants=sources,
                external_participants={"out-of-band-overlay-maintenance": sources["archive_overlays"]})


def build(root, transition=None):
    archives, inputs, previous = prior.construct()
    require(sha(archives["v2"]) == "388b809911b45d28c4647887c1f1e3f073867a5096c8f01b7764d559bfb84519"
            and previous == json.loads(prior.REVIEW.read_bytes()), "candidate drift")
    files = unpack(archives["v2"])
    old = unpack(archives["rollback"])
    revision, tree, patch, bundle = support_revision(root, files[prior.STATE])
    if transition:
        revision, tree, patch, bundle = transition(root, files, revision)
    for name, data in files.items():
        if name.startswith("support/"):
            require((root / "successor" / name[8:]).read_bytes() == data, "support leaf mismatch")
    dispatcher = files[WORKER]
    files[WORKER] = replace_once(dispatcher, f'SUPPORT_SHA = "{SUPPORT}"'.encode(),
                                 f'SUPPORT_SHA = "{revision}"'.encode())
    files[LAUNCHER] = replace_once(files[LAUNCHER], sha(dispatcher).encode(), sha(files[WORKER]).encode())
    old_set, new_set = inventory(old), inventory(files)
    changed = {"state", "dispatcher"}
    if transition:
        changed.add("ordinary_generation")
    require({k for k, value in new_set["source_participants"].items()
             if old_set["source_participants"][k] != value} == changed
            and old_set["external_participants"] == new_set["external_participants"], "writer delta")
    del files["manifest.json"]
    report = dict(request=REQUEST, execution_authority=False, installable=False,
                  platform=PARENT, verifier=prior.BASE, service_base=prior.PINS["service"],
                  candidate_sha256=previous["archive_sha256"], rollback_sha256=sha(archives["rollback"]),
                  support_parent=SUPPORT, support_revision=revision, support_tree=tree,
                  support_patch_sha256=sha(patch), support_bundle_sha256=sha(bundle),
                  image=json.loads(inputs["validation-partitions.json"])["image"]["sha256"],
                  writer_inputs=new_set, writer_inputs_sha256=sha(canonical(new_set)),
                  previous_writer_inputs_sha256=sha(canonical(old_set)),
                  production_writer_policy_sha256=None, production_generation_receipt_sha256=None,
                  leaves={k: sha(raw) for k, raw in files.items()})
    if transition:
        report.update(request=transition.request, platform=transition.platform,
                      intermediate_support=transition.parent)
    files["manifest.json"] = canonical(report)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, raw in sorted(files.items()):
            member = tarfile.TarInfo(name)
            member.size, member.mode = len(raw), 0o444
            tar.addfile(member, io.BytesIO(raw))
    release = buf.getvalue()
    report.update(archive_sha256=sha(release), manifest_sha256=sha(files["manifest.json"]))
    # Field inventory only. Inode-dependent values must come from native custody.
    stamp = "dev ino mode uid gid nlink size mtime_ns ctime_ns".split()
    report["generation_receipt_fields"] = dict(
        version=1, namespace="ordinary-generation-v1", image_sha256=report["image"],
        directory_identity="dev ino uid gid permissions".split(),
        custody_lock="device inode uid gid mode sha256".split(),
        writer_policy_sha256="SHA-256 of complete canonical held policy including LF",
        legacy_boundary="count created_through identity_sha256".split(),
        image_identity=stamp, manifest_identity=stamp, manifest_sha256="SHA-256 of exact manifest bytes")
    outputs = {"support.bundle": bundle, "support.diff": patch, "handoff.tar": release,
               "rollback.tar": archives["rollback"],
               "handoff.json": (json.dumps(report, sort_keys=True, indent=2)+"\n").encode()}
    return outputs, inputs


def verify(retain=False, transition=None):
    with tempfile.TemporaryDirectory(dir=prior.ROOT) as a, tempfile.TemporaryDirectory(dir=prior.ROOT) as b:
        root = Path(a)
        outputs, inputs = build(root, transition)
        require((outputs, inputs) == build(Path(b), transition), "non-reproducible support or release")
        review = transition.review if transition else REVIEW
        require(outputs["handoff.json"] == review.read_bytes(), "detached handoff drift")
        for role, archive in (("v2", "handoff.tar"), ("rollback", "rollback.tar")):
            data = outputs[archive]
            put(root, role+".tar", data)
            for name, raw in unpack(data).items():
                put(root / role, name, raw)
        put(root, "handoff.json", outputs["handoff.json"])
        for name, raw in inputs.items():
            put(root / "inputs", name, raw)
        fixture = "transition_fixture.py" if transition else "handoff_fixture.py"
        fixture = getattr(transition, "fixture", fixture)
        for script, role, mode in ((fixture, "v2", "handoff"), ("layout_replay_v2.py", "rollback", "legacy")):
            if role == "v2" and hasattr(transition, "replay"):
                transition.replay(root)
            subprocess.run([sys.executable, "-IB", *(["-O"] if sys.flags.optimize else []),
                            HERE/script, role, mode], cwd=root, check=True, env=environment(root))
            readback(root / role, unpack((root / (role+".tar")).read_bytes()))
        if retain:
            dest = prior.ROOT / ".verification" / getattr(transition, "folder", "existing-a5" if transition else "release-handoff")
            require(dest.resolve() == dest, "aliased output")
            if not dest.exists():
                dest.mkdir(mode=0o700, parents=True)
                for name, data in outputs.items():
                    put(dest, name, data)
            readback(dest, outputs)
        print("Verified", sha(outputs["handoff.tar"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--retain", action="store_true")
    verify(parser.parse_args().retain)
