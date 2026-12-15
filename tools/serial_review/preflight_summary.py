"""Offline digest checks, never a deployment readiness or release decision."""
import argparse
import json
from pathlib import Path
import sys
import tarfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import install_review as review

ERRORS = (ValueError, KeyError, TypeError, OSError, RecursionError, tarfile.TarError)

def read_bounded(path, limit):
    with path.open("rb") as stream:
        return stream.read(limit + 1)

def report(survey_path=None, baseline=None, observation=None):
    rows = {}
    expected = compared = None
    try:
        if review.code_digest() != "66136318a286a6c6c931dea668174aadcb26cf864b9ef1fa1d046dc4a7d04311":
            raise ValueError("unreviewed installer source")
        expected = review.survey.packet()
        old, new = (
            review.sources(review.survey.pinned(review.survey.PACKET / name, digest), digest)[1]
            for name, digest in (("rollback.tar", review.OLD), ("handoff.tar", review.NEW))
        )
        review.require(review.pins(old, new) == expected, "survey packet differs")
        rows["pinned_source_packet"] = "PASS"
    except FileNotFoundError:
        rows["pinned_source_packet"] = "MISSING"
    except ERRORS:
        rows["pinned_source_packet"] = "INVALID"

    rows["survey_bytes_against_supplied_baseline"] = "MISSING"
    if survey_path is not None and baseline is not None and rows["pinned_source_packet"] == "PASS":
        try:
            review.require(review.digest(baseline), "invalid baseline")
            compared = review.survey.compare(read_bounded(survey_path, 16384), expected, baseline)
            rows["survey_bytes_against_supplied_baseline"] = "PASS"
        except FileNotFoundError:
            pass
        except ERRORS:
            rows["survey_bytes_against_supplied_baseline"] = "INVALID"

    rows["stage_input_digest_consistency"] = "MISSING"
    if observation is not None and compared is not None:
        try:
            raw = read_bounded(observation, 4096)
            review.require(len(raw) <= 4096, "oversize observation")
            data = json.loads(raw.decode("ascii"))
            review.require(review.canonical(data) == raw and data["survey"] == compared,
                           "noncanonical or different survey")
            review.request("stage", data)  # Deliberately discard the digest; do not emit a signing target.
            rows["stage_input_digest_consistency"] = "PASS"
        except FileNotFoundError:
            pass
        except ERRORS:
            rows["stage_input_digest_consistency"] = "INVALID"

    rows["independent_authority_and_native_evidence"] = "MISSING"
    next_action = {
        "pinned_source_packet": "Supply the complete reviewed packet in a separate review checkout.",
        "survey_bytes_against_supplied_baseline":
            "Obtain two independently gathered stopped custody surveys and the independently pinned baseline.",
        "stage_input_digest_consistency":
            "Supply the canonical stage observation bound to that survey comparison.",
        "independent_authority_and_native_evidence":
            "Have the authorized operator verify the native fence, claims, teardown, rollback closure and signer.",
    }
    first = next(key for key, state in rows.items() if state != "PASS")
    return dict(mode="offline-review-only", install_authorized=False, checks=rows,
                next_action=next_action[first])

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--survey-copy", type=Path)
    parser.add_argument("--detached-baseline")
    parser.add_argument("--stage-observation-copy", type=Path)
    args = parser.parse_args()
    print(review.canonical(report(args.survey_copy, args.detached_baseline,
                                  args.stage_observation_copy)).decode(), end="")
    return 2

if __name__ == "__main__":
    sys.exit(main())
