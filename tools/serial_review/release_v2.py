"""Build an inert, deterministic source overlay in memory. Print its inventory only."""
from hashlib import sha256
import io
import json
from pathlib import Path
import tarfile

from tools.core_custody_epoch4.core_retry_v2 import BASE, FIXED, HEADER, signatures

ROOT = Path(__file__).resolve().parents[2]
WORKER = "tools/strix_pilot.py"
STATE = "tools/runner_fleet/state.py"
INPUTS = {
    WORKER: "bdc6ece785b93e78091b65488fe71b8a40d7a33eb56887a54929f64cd04e5fc7",
    STATE: "33768919e8a59902c04a725c784dd0cbd0d7d8e249141c46d1815ec2df7deca2",
}
MANIFEST = ROOT / "docs/core-serial-review/release-v2.json"


def sha(data):
    return sha256(data).hexdigest()


def read(name):
    path = ROOT / name
    if path.resolve() != path or not path.is_file():
        raise ValueError("missing or linked input")
    data = path.read_bytes()
    if name in INPUTS and sha(data) != INPUTS[name]:
        raise ValueError("unexpected Platform input")
    return data


def replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError("source seam changed")
    return text.replace(old, new)


def worker():
    text = replace(read(WORKER).decode(), "                       ordinary_retry=None):",
                   "                       ordinary_retry=None, retry_v2=None):")
    return replace(text, "    if ordinary_retry is not None:", '''    if retry_v2 is not None:
        from tools.core_custody_epoch4.core_retry_v2 import Registration

        if (type(retry_v2) is not Registration or image_receipt is not retry_v2.receipt
                or custody_proof is not None or ordinary_retry is not None or reservation != {}):
            raise RoutingError("incompatible V2 registration")
        return retry_v2.reserve(state, job, details)
    if ordinary_retry is not None:''').encode()


def state():
    text = replace(read(STATE).decode(), "        ordinary_retry_proof: Any = None,",
                   """        ordinary_retry_proof: Any = None,
        retry_v2: Any = None,
        preview_v2: Any = None,""")
    text = replace(text, "        guard = nullcontext()", """        guard = nullcontext()
        if retry_v2 is not None or preview_v2 is not None:
            from tools.core_custody_epoch4.core_retry_v2 import Registration, Preview

            if (type(retry_v2) is not Registration or type(preview_v2) is not Preview
                    or capacity != 2 or binding is not None
                    or ordinary_retry is not None or ordinary_retry_proof is not None):
                raise SchemaRejected("incompatible V2 reservation")
            guard = retry_v2.guard(self)""")
    text = replace(text, "        with guard, self.transaction():",
                   """        with guard, self.transaction():
            claim = (retry_v2.claim(self, job, details, preview_v2)
                     if retry_v2 is not None else None)""")
    return replace(text, "            if retry_record is not None:", """            if claim is not None:
                record_details["ordinary_core_retry_v2"] = claim
            if retry_record is not None:""").encode()


def build():
    files = {WORKER: worker(), STATE: state()}
    for path in (ROOT / "tools/runner_fleet").glob("*.py"):
        name = path.relative_to(ROOT).as_posix()
        if name != STATE:
            files[name] = read(name)
    for leaf in ("core_retry_evidence", "core_retry_gate_v1", "core_retry_observer_v1",
                 "core_retry_native_v1", "core_retry_hooks_v1", "core_retry_registration_v1",
                 "core_retry_v2", "core_retry_signatures_v2"):
        name = f"tools/core_custody_epoch4/{leaf}.py"
        files[name] = read(name)
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, data in sorted(files.items()):
            item = tarfile.TarInfo(name)
            item.size, item.mode = len(data), 0o444
            archive.addfile(item, io.BytesIO(data))
    raw = stream.getvalue()
    manifest = dict(base=BASE, source_parent="c80ba7a7e6300cade10f304baa310da25071aa9c",
                    dependency={"cryptography": signatures.CRYPTOGRAPHY},
                    signature_domains=signatures.PURPOSES, authority=False, installable=False, format="USTAR",
                    inputs=INPUTS, grant_header=HEADER, fixed_scope=FIXED,
                    release_sha256=sha(raw), bytes=len(raw),
                    leaves={k: sha(v) for k, v in files.items()})
    return raw, (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()


if __name__ == "__main__":
    print(build()[1].decode(), end="")
