import unittest

from eval.compare import Decisions, Summary, compare
from test_eval_provenance import PROVENANCE


def summary(runs=1, **overrides):
    rubric_hash = overrides.pop("rubric_sha256", "a" * 64)
    row = {
        "id": "S-01", "type": "direct", "expected_state": "answer", "actual_state": "answer",
        "gold_rank": 1, "citation_valid": True, "required_points_hit": 3, "required_points_total": 3,
        "elapsed_ms": 1, "failure_category": None,
        **overrides,
    }
    return Summary.model_validate({
        **PROVENANCE, "run_date": "2026-11-23", "rubric_sha256": rubric_hash, "runs": [[row] for _ in range(runs)],
    })


class CompareTests(unittest.TestCase):
    def test_four_metric_comparison_ignores_latency(self):
        baseline = summary(3, gold_rank=2)
        self.assertEqual(compare(baseline, summary(gold_rank=1, elapsed_ms=7000)), [])
        self.assertEqual(compare(baseline, summary(gold_rank=3, actual_state="clarify", citation_valid=False,
                                                   required_points_hit=2)), [
            ("S-01", "gold_rank"), ("S-01", "actual_state"), ("S-01", "required_points_hit"),
            ("S-01", "citation_valid"),
        ])

    def test_invalid_baseline_inputs_cannot_silently_pass(self):
        original = summary(3)
        self.assertEqual(compare(original, summary(rubric_sha256="b" * 64)), [("-", "rubric_sha256")])
        self.assertEqual(compare(original, summary(required_points_hit=None)), [("S-01", "required_points_hit")])
        self.assertEqual(compare(summary(1), summary()), [("-", "runs")])

    def test_rank_inconsistency_blocks_unless_explicitly_adjudicated(self):
        baseline = summary(3)
        baseline.runs[1][0].gold_rank = 2
        self.assertEqual(compare(baseline, summary()), [("S-01", "gold_rank")])
        decision = Decisions(adjacent_rank_ids=["S-01"])
        self.assertEqual(compare(baseline, summary(gold_rank=2), decision), [])
        self.assertEqual(compare(baseline, summary(gold_rank=3), decision), [("S-01", "gold_rank")])

    def test_flaky_requires_signed_decision_and_two_out_of_three(self):
        baseline = summary(3)
        baseline.runs[1][0].required_points_hit = 2
        self.assertEqual(compare(baseline, summary()), [("S-01", "flaky")])
        decision = Decisions(flaky_ids=["S-01"])
        self.assertEqual(compare(baseline, summary(), decision), [("S-01", "runs")])
        current = summary(3, required_points_hit=2)
        current.runs[0][0].required_points_hit = 1
        self.assertEqual(compare(baseline, current, decision), [])
        current.runs[1][0].citation_valid = False
        self.assertEqual(compare(baseline, current, decision), [
            ("S-01", "required_points_hit"), ("S-01", "citation_valid"),
        ])

    def test_existing_invalid_citations_are_compared_to_the_worst_observation(self):
        baseline = summary(3)
        baseline.runs[1][0].citation_valid = False
        self.assertEqual(compare(baseline, summary(citation_valid=False)), [])


if __name__ == "__main__":
    unittest.main()
