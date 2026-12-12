"""No-apply surface and detached installation scope."""
from contextlib import redirect_stdout
import io
import json
import sys
import unittest
from unittest.mock import patch

from tools.serial_review import install_review as review


class Review(unittest.TestCase):
    def setUp(self):
        self.row = {k: review.sha(k.encode()) for k in review.FIELDS}
        self.row["installer"] = review.code_digest()

    def test_distinct_actions(self):
        scopes = {review.request(action, self.row) for action in review.STEPS}
        self.assertEqual(len(scopes), 5)

    def test_every_digest_required(self):
        for k in self.row:
            with self.subTest(field=k), self.assertRaises(ValueError):
                review.request("stage", self.row | {k: "0"*64})

    def test_wrong_scope(self):
        for changes in ({"extra": True}, {"installer": review.NEW},
                        {"prior_policy": self.row["next_policy"]}):
            with self.assertRaises(ValueError):
                review.request("stage", self.row | changes)

    def test_no_apply_command(self):
        with patch.object(review.survey, "packet") as packet, redirect_stdout(io.StringIO()):
            for args in (["stage"], ["--apply"], ["--request", "reset"], ["--packet", "stage"]):
                self.assertEqual(review.main(args), 2)
            packet.assert_not_called()

    def test_stdin(self):
        raw = review.canonical(self.row)
        with patch.object(review.survey, "packet", return_value={}), \
             patch.object(review.survey, "pinned"), patch.object(review, "sources", return_value=({}, {})), \
             patch.object(review, "pins", return_value={}):
            for data in (raw, raw[:-1], b'{"lock":"x",' + raw[1:], b" " * 4097, b"[]"):
                with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))), \
                     redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(review.main(["--request", "stage"]), 0 if data == raw else 2)
                result = json.loads(out.getvalue())
                self.assertFalse(result["apply"] or result["execution_authority"])
                self.assertEqual("request_sha256" in result, data == raw)
