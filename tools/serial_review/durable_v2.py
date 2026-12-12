"""Append the durable reader to the exact offline f83ad9a0 package."""
import argparse
import itertools
import json
import subprocess
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import transition_v2 as prior
from transition_v2 import GEN, base, replace_once, require, sha


def launcher(raw):
    text = replace_once(raw.decode(), "def main(*, retry_v2_provider=None):",
                        "def main(*, retry_v2_provider=None, protected_factory=None):")
    return replace_once(text, "        return d.main()", """        require(callable(retry_v2_provider) and callable(protected_factory),
                "durable ordinary admission is unconfigured")
        # No installed module alias or support path selected by the caller.
        support = d.SUPPORT / "tools"
        import subprocess
        git = ["git", "-C", str(d.SUPPORT)]
        require(subprocess.check_output(git + ["rev-parse", "HEAD"], text=True).strip() == d.SUPPORT_SHA
                and not subprocess.check_output(git + ["status", "--porcelain"]),
                "unreviewed support")
        target = support / "runner_fleet/ordinary_generation.py"
        verified(target, REVIEWED_SUPPORT["ordinary_generation.py"], root_only=False)
        sys.path.insert(0, str(support))
        try:
            generation = importlib.import_module("runner_fleet.ordinary_generation")
        finally:
            sys.path.remove(str(support))
        require(Path(generation.__file__) == target, "wrong generation reader")
        with generation.protected(protected_factory(generation.Protected)):
            return d.main()""").encode()


def child(root, files, parent):
    intermediate, _, _, bundle = prior.child(root, files, parent)
    require(intermediate == child.parent
            and sha(bundle) == "f13346beb6bf22b6f0f6ab120bb20d8040a99dd00f01126cc74693d693496bca",
            "f83ad9a0 support drift")
    code = files["support/"+GEN].decode()
    code = replace_once(code, 'kind="strix-existing-a5-v1"', 'kind="strix-durable-a5-v1", domain=_domain(m)')
    code = code.replace("PROTECTED is not None", "type(PROTECTED) is Protected")
    code = code.replace("PROTECTED.selection()", "_selection(m)")
    code = replace_once(code, 'action = "retire" if phase == "retiring"',
                        'action = "retire" if phase in ("retiring", "retired")')
    # Share the existing signature checks with the final witness publication.
    start = code.index("    digest = _sha(canonical(dict(action=action")
    end = code.index("    _need(_selection(m) == selection and", start)
    checks = code[start:end]
    code = code[:start] + "    pin, package_pin = _authorize(release, record, action)\n" + code[end:]
    code = replace_once(code, "    return release, record", """    return release, record


def _authorize(release, record, action):
    from tools.core_custody_epoch4 import core_retry_signatures_v2 as signatures
""" + checks + "    return pin, package_pin")
    code = replace_once(code, 'def verify_selection(m, image, sha256, selected):',
                        '''def verify_selection(state, image, sha256, selected):
    m = state.image_maintenance
    _check_ledger(state)''')
    code = replace_once(code, '"""One-shot protected operation. No implementation of the protected store here."""',
                        '"""Append one verified transition under exclusive custody and manager."""')
    start = code.index("            current = _cohorts(rows, baseline)")
    code = code[:start] + '''            _check_idle(m, rows, baseline, image)
        source = (before, None if before == "original" else record)
        _publish(state, source, (after, record))
''' + (base.HERE / "durable_a5.py.inc").read_text()
    installed = "installed/ordinary_generation.py"
    files[base.LAUNCHER] = launcher(replace_once(
        files[base.LAUNCHER], sha(files[installed]).encode(), sha(code.encode()).encode()))
    files["support/"+GEN] = files[installed] = code.encode()
    files[base.prior.STATE] = replace_once(files[base.prior.STATE],
        b"verify_selection(self.image_maintenance,", b"verify_selection(self,")
    return prior.commit(root, files, intermediate, (GEN, base.STATE), "durable",
                        b"Bind one-shot a5 selection to witnessed immutable history (offline review)\n")


child.parent = "1d7b26bff8ede26d839f5fbb1d54381dcafa380d"
child.platform = "f83ad9a0d4e27350a54d0b2b3b2a8166c62b315d"
child.request = "DOT-STRIX-20261212T0904Z-DURABLE-A5"
child.review = base.REVIEW.with_name("durable-a5.json")
child.folder = "durable-a5"
child.fixture = "durable_fixture.py"


def restart_matrix(root):
    runner = [sys.executable, "-IB", *(["-O"] if sys.flags.optimize else []),
              base.HERE / "durable_restart.py", "v2", "handoff"]
    subprocess.run(runner, input=base.canonical(dict(index=0, op="denied")),
                   cwd=root, env=base.environment(root), check=True, timeout=30)
    actions = ("stage", "activate", "retire")
    points = ("clean", "before", "between", "after")
    for index, (action, point) in enumerate(itertools.product(actions, points)):
        request = dict(index=index, action=action, point=point)
        for op in ("prepare", "advance", "check"):
            result = subprocess.run(
                runner,
                input=base.canonical(request | dict(op=op)), capture_output=True,
                cwd=root, env=base.environment(root), timeout=90)
            interrupted = op == "advance" and point != "clean"
            require(result.returncode == (86 if interrupted else 0)
                    and (interrupted or b"Ran 1 test" in result.stderr),
                    f"{action}/{point}/{op}: {result.stderr.decode()[-3000:]}")
            if op == "prepare":
                request["public"] = json.loads(result.stdout)
        print("restart verified", action, point, flush=True)


child.replay = restart_matrix


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--retain", action="store_true")
    base.verify(parser.parse_args().retain, child)
