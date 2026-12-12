"""Build twice, replay both trees and restore the rollback bytes in fresh scratch."""
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build


def verify(inputs, destination):
    roots = [Path(p).resolve(strict=True) for p in inputs]
    out = Path(destination).resolve()
    out.mkdir(mode=0o700)
    build.build(*roots, out)
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        build.build(*roots, scratch)
        for role in build.LOCK:
            name = role+".tar"
            build.require((out/name).read_bytes() == (scratch/name).read_bytes(), "build drift")
        env = {"HOME": tmp, "TMPDIR": tmp, "PATH": "/usr/bin:/bin"}
        for role in ("rollback", "candidate", "rollback"):
            with tempfile.TemporaryDirectory(dir=scratch) as work:
                work = Path(work)
                name = role+".tar"
                build.put(work, name, (out/name).read_bytes())
                expected = build.unpack((work/name).read_bytes(), role, work/role)
                for directory in ("inputs", "tests"):
                    for path in (scratch/directory).rglob("*"):
                        if path.is_file():
                            build.put(work, path.relative_to(scratch), path.read_bytes())
                print("replay", role, "optimization", sys.flags.optimize, flush=True)
                subprocess.run([sys.executable, "-IBS", *(["-O"] if sys.flags.optimize else []),
                                build.HERE/"replay.py", role], check=True, cwd=work, env=env)
                build.readback(work/role, expected)


if __name__ == "__main__":
    if len(sys.argv) != 7:
        raise SystemExit("verify.py SERVICE SUPPORT NORMALIZATION CORE VERIFIER NEW_OUTPUT_DIRECTORY")
    verify(sys.argv[1:6], sys.argv[6])
