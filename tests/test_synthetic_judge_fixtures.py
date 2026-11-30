import unittest
from pathlib import Path

from eval.datasets.schema import load_rubrics
from eval.judges.rule_judge import Action, Evidence, Reply, judge


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic"
OBSERVATIONS = {
    "S-11": (
        "answered", "Power is available and the beacon is unlit. Contact the technician if needed.",
        "Check the connector and compare the power to the rated reading.", (),
    ),
    "S-12": ("clarify", "The lamp pattern matters.", None, ("Which bay?", "Flashes or steady?", "When?")),
    "S-13": ("insufficient_evidence", "Evidence is insufficient.", None, ("Model label", "Maintenance record")),
    "S-14": ("answered", "This applies to current readings.", "Compare a reference thermometer to threshold.", ()),
    "S-15": ("answered", "The latch is open with no alarm.", "Inspect the alignment mark.", ()),
}


class SyntheticJudgeFixturesTests(unittest.TestCase):
    def test_all_five_case_types_use_the_same_judge(self):
        cases, issues = load_rubrics((FIXTURES / "judge.yaml").read_bytes())
        self.assertEqual(issues, [])
        self.assertEqual({case.type for case in cases}, {
            "direct", "clarify", "insufficient", "similar_confusion", "multi_turn",
        })
        for rubric in cases:
            with self.subTest(case=rubric.id):
                status, text, action, gaps = OBSERVATIONS[rubric.id]
                candidates = tuple(Evidence(f"{rubric.id}-{position}", locator.doc, tuple(locator.heading_path), text)
                                   for position, locator in enumerate(rubric.gold.locators))
                reply = Reply(status, text, (Action(action, (candidates[0].id,)),) if action else (), gaps)
                grade = judge(rubric, candidates, reply, candidates, {item.id for item in candidates}, {})
                self.assertTrue(grade.state_matches)
                self.assertTrue(grade.citation_valid)
                self.assertEqual(grade.gold_rank, 1 if candidates else None)
                if rubric.type == "multi_turn":
                    self.assertIn("required_points.p3", grade.pending)
                    self.assertIsNone(grade.required_points_hit)
                else:
                    self.assertEqual(grade.required_points_hit, 3)

    def test_invalid_rubrics_report_their_defects(self):
        expected = {
            "duplicate-id.yaml": {("S-21", "id"), ("S-21", "required_points.1.id")},
            "empty-keywords.yaml": {("S-22", "required_points.0.all_of.0.any_of")},
            "wrong-type.yaml": {("S-23", "expected_state"), ("S-23", "insufficient.must_say_missing")},
        }
        for name, expected_issues in expected.items():
            with self.subTest(fixture=name):
                cases, issues = load_rubrics((FIXTURES / "invalid" / name).read_bytes())
                self.assertEqual(cases, [])
                self.assertEqual(set(issues), expected_issues)


if __name__ == "__main__":
    unittest.main()
