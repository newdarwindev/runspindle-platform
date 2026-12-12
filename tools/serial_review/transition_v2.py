"""Build an inactive child of the verified 96834a61 support bundle."""
import argparse
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import handoff_v2 as base
from build import require, replace_once, sha

GEN = "tools/runner_fleet/ordinary_generation.py"


def child(root, files, parent):
    require(parent == child.parent, "unreviewed intermediate support")
    repo = root / "successor"
    env = base.environment(root)
    for role in ("AUTHOR", "COMMITTER"):
        env.update({f"GIT_{role}_NAME": "Strix offline review",
                    f"GIT_{role}_EMAIL": "fixture@example.invalid",
                    f"GIT_{role}_DATE": "1797065340 +0000"})

    def git(*args, data=b"", directory=repo):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", directory,
                                        "-c", "pack.threads=1", *args], input=data, env=env)

    # Keep native bundle verification and reference classification. Require
    # the protected transition even for a newly fabricated 'matching' receipt.
    code = files["support/"+GEN].decode()
    code = replace_once(code, "        if canonical(value) != canonical(expected):",
                        """        prior = _original_policy(m.held_policy())
        expected = expected | {"writer_policy_sha256": prior}
        if raw != canonical(expected):""")
    code = replace_once(code, "def verify_bundle(m: ImageMaintenance, image: Path, sha256: str) -> dict[str, Any]:",
                        'def _bundle(m, image, sha256, phase):')
    code = replace_once(code, '        return value["legacy_boundary"]',
                        '        return value["legacy_boundary"], _transition(m, sha256, raw, prior, phase)')
    code = replace_once(code, "sha256: str) -> None:\n    baseline = verify_bundle(m, image, sha256)",
                        'sha256: str) -> str:\n    baseline, (release, _) = _bundle(m, image, sha256, "active")')
    files["support/"+GEN] = (code + "    return release\n" +
                              (base.HERE / "existing_a5.py.inc").read_text()).encode()
    installed = "installed/ordinary_generation.py"
    launcher = base.LAUNCHER
    files[launcher] = replace_once(files[launcher], sha(files[installed]).encode(),
                                   sha(files["support/"+GEN]).encode())
    files[installed] = files["support/"+GEN]
    files[base.prior.STATE] = replace_once(files[base.prior.STATE],
        b"                            verify_admission(", b"                            selected = verify_admission(")
    files[base.prior.STATE] = replace_once(files[base.prior.STATE],
        b"                    image_reference = ImageMaintenance.image_reference(",
        b"""                            if retry_v2 is None or retry_v2.release != selected:
                                raise SchemaRejected("existing a5 requires the selected V2 release")
                    image_reference = ImageMaintenance.image_reference(""")
    files[base.prior.STATE] = replace_once(files[base.prior.STATE],
        b"            occupied = self.active()", b"""            if retry_v2 is not None:
                from .ordinary_generation import verify_selection
                verify_selection(self.image_maintenance, image_file, image_sha, selected)
            occupied = self.active()""")
    for path in (GEN, base.STATE):
        (repo / path).write_bytes(files["support/"+path])
    git("add", "--", GEN, base.STATE)
    tree = git("write-tree").decode().strip()
    rev = git("commit-tree", tree, "-p", parent,
              data=b"Require protected one-shot existing a5 transition (offline review)\n").decode().strip()
    git("update-ref", base.REF, rev, parent)
    bundle = root / "transition.bundle"
    git("bundle", "create", "--version=2", bundle, base.REF, "^"+base.SUPPORT)
    restored = root / "restored"
    git("bundle", "verify", bundle, directory=restored)
    git("bundle", "unbundle", bundle, directory=restored)
    require(not git("status", "--porcelain") and
            git("rev-parse", rev+"^", directory=restored).decode().strip() == parent and
            git("diff", "--name-only", parent, rev).decode().splitlines() == [GEN, base.STATE] and
            all(git("show", rev+":"+path, directory=restored) == files["support/"+path]
                for path in (GEN, base.STATE)), "support child drift")
    return rev, tree, git("diff", "--full-index", "--no-ext-diff", base.SUPPORT, rev), bundle.read_bytes()


child.parent = "96834a6170b13d089c9ad117a9c4879b61367fde"
child.platform = "1fe1d9082d49606194a459326088fdce97962b3d"
child.request = "DOT-STRIX-20261212T0849Z-EXISTING-A5-TRANSITION"
child.review = base.REVIEW.with_name("existing-a5.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--retain", action="store_true")
    base.verify(parser.parse_args().retain, child)
