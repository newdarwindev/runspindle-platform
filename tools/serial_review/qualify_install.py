"""Exercise the guarded installer only in a new private offline replay child."""
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from durable_v2 import base, child
import install_review as check


def run():
    check.require(check.main(["--packet"]) == 0, "missing verified packet")
    with tempfile.TemporaryDirectory(dir=base.prior.ROOT) as directory:
        root = Path(directory)
        outputs, inputs = base.build(root, child)
        for name, data in outputs.items():
            check.require(data == (check.survey.PACKET / name).read_bytes(), "reconstruction drift")
        for name, data in inputs.items():
            base.put(root / "inputs", name, data)
        base.put(root, "handoff.json", outputs["handoff.json"])
        for role, archive in (("v2", "handoff.tar"), ("rollback", "rollback.tar")):
            base.put(root, role+".tar", outputs[archive])
            for name, data in base.unpack(outputs[archive]).items():
                base.put(root / role, name, data)
        for script, role, mode in (("install_fixture.py", "v2", "handoff"),
                                   ("layout_replay_v2.py", "rollback", "legacy")):
            subprocess.run([sys.executable, "-IB", *(["-O"] if sys.flags.optimize else []),
                            base.HERE / script, role, mode], cwd=root, check=True,
                           env=base.environment(root), timeout=180)
        for role in ("v2", "rollback"):
            base.readback(root / role, base.unpack((root / (role+".tar")).read_bytes()))


if __name__ == "__main__":
    run()
