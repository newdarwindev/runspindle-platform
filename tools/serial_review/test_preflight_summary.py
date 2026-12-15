from pathlib import Path
import tempfile
from unittest import TestCase, main
from unittest.mock import patch

from preflight_summary import report, review

class Offline(TestCase):
    def test_absent_packet(self):
        with patch.object(review.survey, "packet", side_effect=FileNotFoundError):
            self.assertEqual(report()["checks"]["pinned_source_packet"], "MISSING")

    def test_bad_packet(self):
        with patch.object(review.survey, "packet", side_effect=ValueError):
            self.assertEqual(report()["checks"]["pinned_source_packet"], "INVALID")

    def test_survey_and_observation_are_structural_only(self):
        s = review.survey
        # Untrusted synthetic test inputs. Stub packet loading only; exercise the real compare/request.
        expected = {"fixture_only": "yes"}
        row = expected | dict.fromkeys(s.BOUND+s.STABLE,"1"*64) | dict.fromkeys(s.OBSERVED,True)
        survey = s.canonical(dict(first=row,second=row))
        baseline = s.sha(s.canonical({k:row[k] for k in s.BOUND}))
        stage = dict.fromkeys(review.FIELDS,"1"*64)
        stage.update(next_policy="2"*64, survey=s.sha(survey), installer=review.code_digest())
        with (tempfile.TemporaryDirectory() as d,
              patch.object(s,"packet",return_value=expected),
              patch.object(s,"pinned",return_value=b"synthetic"),
              patch.object(review,"sources",return_value=({},{})),
              patch.object(review,"pins",return_value=expected)):
            p,q = Path(d)/"survey",Path(d)/"stage"
            p.write_bytes(survey)
            q.write_bytes(s.canonical(stage))
            good = report(p,baseline,q)
            self.assertEqual(list(good["checks"].values()),["PASS","PASS","PASS","MISSING"])
            self.assertIs(good["install_authorized"], False)
            self.assertNotIn("request_sha256", good)
            q.write_bytes(s.canonical(stage|{"survey":"3"*64}))
            self.assertEqual(report(p,baseline,q)["checks"]["stage_input_digest_consistency"],"INVALID")
            p.write_bytes(s.canonical(dict(first=row,second=row|{"writers_fenced":False})))
            bad=report(p,baseline,q)["checks"]
            self.assertEqual(bad["survey_bytes_against_supplied_baseline"],"INVALID")
            self.assertEqual(bad["stage_input_digest_consistency"],"MISSING")

if __name__ == "__main__":
    main()
