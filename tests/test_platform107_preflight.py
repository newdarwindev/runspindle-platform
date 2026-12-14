import hashlib
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tools import platform107_preflight as p
from tools.runner_fleet import ordinary_generation as gen, stage_image as shared


class Review(unittest.TestCase):
    raw = b"synthetic test manifest only"

    def projection(self):
        return p.scope() | {"legacy_sha256": hashlib.sha256(self.raw).hexdigest()}

    def setUp(self):
        self.v = p._Verified(
            approval=self.projection(), statement=self.projection(),
            observed=self.projection(), legacy_bytes=self.raw,
            current=True, donor_bound=True, unused=True, immutable=True,
            destination=p.DEST, status="absent",
        )

    def result(self, v, code):
        with patch.object(p, "_authenticated_snapshot", return_value=v):
            self.assertEqual(p.main([]), code)

    def test_exact(self):
        raw = json.dumps(p.scope(), sort_keys=True).encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "b8ccc0c49a3a8d9c16aea61196b856230c090c63b749631f1524101afab4d410")
        self.result(self.v, 0)
        self.assertEqual(p.main([]), 2)

    def test_no_authority(self):
        self.assertEqual(p.main([]), 2)
        self.assertEqual(p.main(["--fixture"]), 2)
        self.result({"verified": True, **p.scope()}, 2)
        with patch.object(p, "_authenticated_snapshot", side_effect=OSError):
            self.assertEqual(p.main([]), 2)

    def test_scope(self):
        for side in ("approval", "observed", "statement"):
            for path in (
                "purpose", "repository", "head", "workflow_id", "destination",
                "legacy_sha256", "sha256", "source_sha",
                "controller_sha256", "recipe_sha256", "tool_closure_sha256",
                "inputs.quality.closure_sha256", "inputs.rust_closure.sha256",
                "inputs.runtime_builder.sha256", "guest.rust_closure_sha256",
                "guest.runtime_builder.archive_sha256",
            ):
                with self.subTest(side=side, field=path):
                    data = node = self.projection()
                    *keys, leaf = path.split(".")
                    for key in keys:
                        node = node[key]
                    node[leaf] = 417676339.0 if leaf == "workflow_id" else "wrong"
                    self.result(self.v._replace(**{side: data}), 3)
                    del node[leaf]
                    self.result(self.v._replace(**{side: data}), 3)

    def test_legacy(self):
        for value in (None, 1, "", "a"*63, "a"*65, "A"*64, "g"*64, "a"*64+"\n"):
            bad = self.projection() | {"legacy_sha256": value}
            self.result(self.v._replace(approval=bad, statement=bad, observed=bad), 3)
        other = b"different synthetic manifest"
        bad = self.projection() | {"legacy_sha256": hashlib.sha256(other).hexdigest()}
        for side in ("approval", "statement", "observed"):
            self.result(self.v._replace(**{side: bad}), 3)
        self.result(self.v._replace(statement=bad, observed=bad, legacy_bytes=other), 3)
        for raw in (other, b"", None):
            self.result(self.v._replace(legacy_bytes=raw), 3)

    def test_trust(self):
        self.result(self.v._replace(approval=None), 2)
        self.result(self.v._replace(statement=None), 3)
        self.result(self.v._replace(current=False), 2)
        self.result(self.v._replace(donor_bound=False), 2)
        self.assertEqual(p.main(["--legacy-sha256", self.projection()["legacy_sha256"]]), 2)

    def test_custody(self):
        self.result(self.v._replace(unused=False), 4)
        self.result(self.v._replace(immutable=1), 4)
        self.result(self.v._replace(immutable=False), 4)

    def test_generation(self):
        for state in ("identical", "partial", "conflict", "symlink", None):
            self.result(self.v._replace(status=state), 5)

    def test_shared(self):
        a5 = shared.DONOR_SHA256
        self.assertNotEqual(a5, p.IMAGE)
        root = Path("/fixture/images")
        image, manifest, receipt = gen.paths(root, a5)
        self.assertEqual(gen.paths(root, p.IMAGE)[0].parent, root / p.DEST)
        self.assertNotEqual(image.parent, root / p.DEST)
        self.result(self.v._replace(destination=str(image.parent.relative_to(root))), 5)
        self.result(self.v._replace(statement=self.projection() | {"sha256": a5}), 3)
        m = SimpleNamespace(lock_path=root / "lock", held_policy=lambda: {"lock_identity": [1]})
        files = {image: ([1], b""), manifest: ([2], b"fixture")}
        with patch.object(gen, "directory_identity", return_value=[3]), \
             patch.object(gen, "_bundle_file", side_effect=lambda m, path, **kw: files[path]):
            baseline = gen.freeze_legacy([])
            raw = gen.canonical(gen.certificate(m, image, manifest, a5, baseline))
            files[receipt] = ([4], raw)
            self.result(self.v, 0)
            self.assertEqual(gen.verify_bundle(m, image, a5), baseline)
            self.assertEqual(gen.canonical(gen.certificate(m, image, manifest, a5, baseline)), raw)
