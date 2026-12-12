"""No-apply receipt comparison. Only fixed local packet files and bounded stdin."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[2]
PACKET = ROOT / ".verification/durable-a5"
DOCS = ROOT / "docs/core-serial-review"
REPORT = "569b73b9d4f7d9fbbeaccb05a64bcc03a61ee7943b460e855451551c436956db"
PRIOR = "8e6a757fe0ad855e07d4cd33e9e346bcc20bbfaa85d147cab94dcf3cb9a57efe"
OFFICIAL = "494d2baad3536e53199f6b8cb9f11b7717b2498eb99301e725e74699bbcc1bdf"
BOUND = ("lock_identity", "manifest", "original_receipt", "original_policy", "legacy_boundary")
STABLE = ("ledger_identity", "claims", "manager_identity", "unit_definition")
OBSERVED = ("host_exact", "sources_clean", "unit_and_imports_exact", "installed_writers_verified",
            "no_guests", "no_slot_owners", "no_active_or_uncertain_rows", "no_pending_mutation",
            "runners_reconciled", "writers_fenced", "immutable_custody", "eight_pins_verified",
            "original_admission_verified", "fresh_readback")


def need(condition):
    if not condition:
        raise ValueError("invalid survey evidence")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def pinned(path, digest):
    need(path.resolve(strict=True) == path)
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 4 << 20)
        raw = stream.read(info.st_size + 1)
        need(len(raw) == info.st_size and sha(raw) == digest and os.path.samestat(info, path.lstat()))
    return raw


def archive(raw, manifest, leaves):
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        members = tar.getmembers()
        need(len(members) == len(leaves) + 1 and all(m.isfile() and m.mode == 0o444 for m in members))
        actual = {m.name: sha(tar.extractfile(m).read()) for m in members}
        need(actual == leaves | {"manifest.json": manifest})


def packet():
    prior = json.loads(pinned(DOCS / "rollback.json", PRIOR))
    new = json.loads(pinned(DOCS / "durable-a5.json", REPORT))
    pinned(ROOT / "tools/strix_custody_preflight.py", OFFICIAL)
    pinned(PACKET / "handoff.json", REPORT)
    pinned(PACKET / "support.bundle", new["support_bundle_sha256"])
    pinned(PACKET / "support.diff", new["support_patch_sha256"])
    for data, file, digest, manifest in (
        (prior, "rollback.tar", new["rollback_sha256"], PRIOR),
        (new, "handoff.tar", new["archive_sha256"], new["manifest_sha256"]),
    ):
        need(data["execution_authority"] is False and data["installable"] is False)
        archive(pinned(PACKET / file, digest), manifest, data["leaves"])
    old = prior["leaves"]
    need(prior["sources"]["service"] == new["service_base"]
         and prior["sources"]["support"] == new["support_parent"])
    return dict(service_revision=new["service_base"], support_revision=new["support_parent"],
                launcher=old["service/tools/strix_ordinary/launcher.py"],
                dispatcher=old["service/tools/strix_pilot.py"],
                current_leaves=sha(canonical(old)), current_writers=new["previous_writer_inputs_sha256"],
                image=new["image"], candidate=new["archive_sha256"], rollback=new["rollback_sha256"],
                candidate_leaves=sha(canonical(new["leaves"])), candidate_writers=new["writer_inputs_sha256"],
                candidate_revision=new["support_revision"], inventory=REPORT, preflight=OFFICIAL)


def compare(raw, expected, baseline):
    """Compare two privately gathered stopped readbacks to a detached baseline pin."""
    need(0 < len(raw) <= 16384)
    doc = json.loads(raw.decode("ascii"))
    need(type(doc) is dict and set(doc) == {"first", "second"} and raw == canonical(doc))
    row = doc["first"]
    need(type(row) is dict and canonical(row) == canonical(doc["second"]))
    need(set(row) == set(expected) | set(BOUND + STABLE + OBSERVED))
    need(all(row[k] == v for k, v in expected.items()))
    need(all(row[k] is True for k in OBSERVED))
    for name in BOUND + STABLE:
        value = row[name]
        need(type(value) is str and re.fullmatch("[0-9a-f]{64}", value) and value != "0"*64)
    need(sha(canonical({k: row[k] for k in BOUND})) == baseline)
    return sha(raw)


def main(argv):
    result = dict(execution_authority=False, apply=False, packet_verified=False, compared=False)
    try:
        need(argv == ["--packet"] or (len(argv) == 2 and argv[0] == "--compare"
                                     and re.fullmatch("[0-9a-f]{64}", argv[1])))
        expected = packet()
        result.update(packet_verified=True, pins=expected)
        if argv[0] == "--compare":
            receipt = compare(sys.stdin.buffer.read(16385), expected, argv[1])
            result.update(compared=True, comparison_sha256=receipt)
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, tarfile.TarError):
        print(canonical(result).decode(), end="")
        return 2
    print(canonical(result).decode(), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
