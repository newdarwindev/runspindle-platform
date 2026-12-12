"""Synthetic stopped observations only. No installed files or live queries."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.serial_review import custody_survey as s


class Survey(unittest.TestCase):
    def setUp(self):
        self.expected = {k: s.sha(k.encode()) for k in
                         ("launcher", "current_writers", "candidate", "rollback", "image")}
        self.row = self.expected | {k: True for k in s.OBSERVED}
        self.row.update({k: s.sha(k.encode()) for k in s.BOUND + s.STABLE})
        self.baseline = s.sha(s.canonical({k: self.row[k] for k in s.BOUND}))

    def raw(self, row=None):
        value = self.row if row is None else row
        return s.canonical({"first": value, "second": value})

    def reject(self, raw):
        with self.assertRaises(ValueError):
            s.compare(raw, self.expected, self.baseline)

    def test_equal(self):
        self.assertEqual(s.compare(self.raw(), self.expected, self.baseline), s.sha(self.raw()))

    def test_all_fields_required(self):
        for name in self.row:
            with self.subTest(name=name):
                self.reject(self.raw({k: v for k, v in self.row.items() if k != name}))

    def test_stale_or_uncertain(self):
        for name in s.OBSERVED:
            for value in (False, 1, None):
                self.reject(self.raw(self.row | {name: value}))

    def test_extra(self):
        self.reject(self.raw(self.row | {"eligible": True}))

    def test_different_observations(self):
        for name in s.STABLE:
            second = self.row | {name: s.sha(b"changed")}
            self.reject(s.canonical({"first": self.row, "second": second}))

    def test_wrong_policy_receipt_or_lock(self):
        for name in s.BOUND:
            self.reject(self.raw(self.row | {name: s.sha(b"wrong")}))

    def test_mixed_release(self):
        for name in self.expected:
            self.reject(self.raw(self.row | {name: s.sha(b"other generation")}))

    def test_unavailable_digest(self):
        for value in ("0"*64, "A"*64, "a"*63, None):
            self.reject(self.raw(self.row | {"claims": value}))

    def test_duplicate_and_noncanonical(self):
        for raw in (b'{"first":{},' + self.raw()[1:], self.raw().rstrip(), b"x"*16385, b""):
            self.reject(raw)

    def test_no_apply(self):
        for args in ([], ["--apply"], ["--packet", "--apply"], ["--compare", "bad"]):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(s.main(args), 2)
            self.assertFalse(any(json.loads(out.getvalue()).values()))

    def test_cli_comparison_gives_no_authority(self):
        source = io.TextIOWrapper(io.BytesIO(self.raw()))
        self.addCleanup(source.close)
        out = io.StringIO()
        with patch.object(s, "packet", return_value=self.expected), patch.object(s.sys, "stdin", source), \
                redirect_stdout(out):
            self.assertEqual(s.main(["--compare", self.baseline]), 0)
        data = json.loads(out.getvalue())
        self.assertTrue(data["compared"])
        self.assertFalse(data["execution_authority"] or data["apply"])
        self.assertNotIn(self.row["claims"], out.getvalue())

    def test_changed_packet(self):
        with patch.object(s, "pinned", side_effect=ValueError), redirect_stdout(io.StringIO()):
            self.assertEqual(s.main(["--packet"]), 2)

    def test_alias_and_hash(self):
        with tempfile.TemporaryDirectory(dir=s.ROOT) as tmp:
            path = Path(tmp) / "test"
            path.write_bytes(b"fixture")
            alias = path.with_name("alias")
            alias.symlink_to(path)
            with self.assertRaises(ValueError):
                s.pinned(alias, s.sha(b"fixture"))
            with self.assertRaises(ValueError):
                s.pinned(path, s.sha(b"wrong"))


if __name__ == "__main__":
    unittest.main()
