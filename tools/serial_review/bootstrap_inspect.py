"""Non-authorizing, fixed user-manager observation. No installer or State import."""
import json
from pathlib import Path
import subprocess
import sys

if __package__:
    from . import install_review as review
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import install_review as review

UNIT = "runspindle-strix-direct.service"
WORKDIR = "45c8196032054a3699052a925b7e065240e57b1ec8a322b969f6e95a8da6ea74"
INSTALLER = "66136318a286a6c6c931dea668174aadcb26cf864b9ef1fa1d046dc4a7d04311"
PACKET = "ce2d18f52d4ae73a4d3ff7831a55eb91ccac0147305aa4db6a503008b173d1c7"
FIELDS = ("Id", "LoadState", "WorkingDirectory", "ActiveState", "SubState", "MainPID", "ControlPID")


def decode(raw):
    review.require(type(raw) is bytes and len(raw) <= 4096, "invalid unit observation")
    rows = raw.decode("ascii").splitlines()
    values = dict(line.split("=", 1) for line in rows)
    review.require(len(rows) == len(FIELDS) and values.keys() == set(FIELDS)
                   and values["Id"] == UNIT and values["LoadState"] == "loaded"
                   and review.sha(values["WorkingDirectory"].encode()) == WORKDIR,
                   "wrong user unit")
    return dict(active=values["ActiveState"] == "active",
                main_present=values["MainPID"].isdecimal() and int(values["MainPID"]) > 0,
                stopped=values["ActiveState"] == "inactive" and values["SubState"] == "dead"
                and values["MainPID"] == values["ControlPID"] == "0")


def observe():
    result = subprocess.run(["/usr/bin/systemctl", "--user", "--no-pager", "--no-ask-password",
                             "show", UNIT, "--property=" + ",".join(FIELDS)],
                            capture_output=True, timeout=5, check=True)
    return decode(result.stdout), review.sha(result.stdout)


def main(argv):
    report = dict(apply=False, authority=False, packet=False, observed=False)
    try:
        review.require(argv == ["--inspect"], "inspection only")
        packet = review.survey.packet()
        review.require(review.sha(review.canonical(packet)) == PACKET
                       and review.code_digest() == INSTALLER, "unreviewed input")
        report["packet"] = True
        first = observe()
        review.require(first == observe(), "unstable unit")
        report.update(first[0], observed=True)
    except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError):
        pass
    print(review.canonical(report).decode(), end="")
    return 0 if report.get("stopped") is True else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
