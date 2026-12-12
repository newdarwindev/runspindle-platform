"""Digest-only installer review. No installer import, host discovery or apply path."""
import io
import json
from pathlib import Path
import re
import sys
import tarfile

if __package__:
    from . import custody_survey as survey
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import custody_survey as survey

sha = survey.sha
canonical = survey.canonical
OLD = "07370248d05e2aa259d0f046af2809de6fe0dde1e6ae4e5eadfa450a278904df"
NEW = "a617ce19f7466eef8958b964c7977ddce85203d509a5b3ee953f5adf83673b13"
SUPPORT = "8aa0164d3a5475472e526e6412a71d2d79d7957f"
PRIOR = "ca221100fa41117f9d8e1b98b05acef885b0e7ff"
POLICY = "writer-policy.json"
# Before selector, before configuration, after selector, after configuration.
STEPS = {
    "stage": ("original", OLD, "staged", OLD),
    "cutover": ("staged", OLD, "active", NEW),
    "rollback": ("active", NEW, "retired", OLD),
    "undo-switch": ("staged", NEW, "staged", OLD),
    "finish-rollback": ("retired", NEW, "retired", OLD),
}
FIELDS = "root fence record lock receipt prior_policy next_policy ledger survey installer".split()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) and value != "0"*64


def sources(raw, expected):
    require(type(raw) is bytes and expected in (OLD, NEW) and sha(raw) == expected,
            "unreviewed archive")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        files = {m.name: tar.extractfile(m).read() for m in tar}
    manifest = json.loads(files.pop("manifest.json"))
    leaves = {name: sha(data) for name, data in files.items()}
    require(manifest["leaves"] == leaves and manifest["installable"] is False
            and manifest["execution_authority"] is False, "source inventory differs")
    return files, manifest


def pins(old, new):
    a, b = old["leaves"], new["leaves"]
    require(old["sources"]["support"] == PRIOR and new["support_revision"] == SUPPORT
            and new["support_parent"] == PRIOR and new["rollback_sha256"] == OLD
            and old["sources"]["service"] == new["service_base"], "unpaired source revisions")
    return dict(service_revision=new["service_base"], support_revision=PRIOR,
                launcher=a["service/tools/strix_ordinary/launcher.py"],
                dispatcher=a["service/tools/strix_pilot.py"],
                current_leaves=sha(canonical(a)), current_writers=new["previous_writer_inputs_sha256"],
                image=new["image"], candidate=NEW, rollback=OLD,
                candidate_leaves=sha(canonical(b)), candidate_writers=new["writer_inputs_sha256"],
                candidate_revision=SUPPORT, inventory=survey.REPORT, preflight=survey.OFFICIAL)


def code_digest():
    here = Path(__file__).resolve().parent
    return sha(canonical({name: sha((here / name).read_bytes())
                          for name in ("guarded_install.py", "install_review.py", "custody_survey.py")}))


def request(action, observation):
    require(action in STEPS and type(observation) is dict and set(observation) == set(FIELDS)
            and all(digest(value) for value in observation.values())
            and observation["installer"] == code_digest()
            and observation["prior_policy"] != observation["next_policy"], "invalid installation scope")
    return sha(canonical(dict(kind="ordinary-a5-install-v1", action=action,
        transition=STEPS[action], inventory=survey.REPORT, candidate=NEW, rollback=OLD,
        support=SUPPORT, predecessor=PRIOR, observation=observation)))


def main(argv):
    result = dict(apply=False, execution_authority=False, verified=False)
    try:
        require(argv == ["--packet"] or (len(argv) == 2 and argv[0] == "--request"
                                        and argv[1] in STEPS), "invalid review command")
        measured = survey.packet()
        old, new = [sources(survey.pinned(survey.PACKET / name, expected), expected)[1]
                    for name, expected in (("rollback.tar", OLD), ("handoff.tar", NEW))]
        require(pins(old, new) == measured, "survey packet differs")
        if argv[0] == "--request":
            raw = sys.stdin.buffer.read(4097)
            value = json.loads(raw.decode("ascii"))
            require(len(raw) <= 4096 and canonical(value) == raw, "invalid digest input")
            result["request_sha256"] = request(argv[1], value)
        result.update(verified=True, installer=code_digest(), packet_sha256=sha(canonical(measured)))
    except (ValueError, TypeError, KeyError, OSError, RecursionError, OverflowError, tarfile.TarError):
        print(canonical(result).decode(), end="")
        return 2
    print(canonical(result).decode(), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
