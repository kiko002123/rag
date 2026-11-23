import unittest

from eval.datasets.schema import Rubric
from eval.judges.rule_judge import Action, Evidence, Reply, judge
from test_eval_schema import direct_rubric


RIGHT = Evidence("00000000-0000-4000-8000-000000000001", "SYN-BEACON", ("1. Location",), "beacon status")
OTHER = Evidence("00000000-0000-4000-8000-000000000002", "SYN-OTHER", ("Location",), "other status")


class RuleJudgeTests(unittest.TestCase):
    def evaluate(self, case=None, reply=None, candidates=(OTHER, RIGHT), fetched=None, manual=None):
        return judge(
            Rubric.model_validate(case or direct_rubric()), candidates,
            reply or Reply("answered", "", (Action("check the beacon", (RIGHT.id,)),)),
            candidates, {RIGHT.id} if fetched is None else fetched, manual or {},
        )

    def test_locator_rank_and_exact_legacy_status_conversion(self):
        grade = self.evaluate()
        self.assertEqual(grade.gold_rank, 2)
        self.assertEqual(grade.actual_state, "answer")
        self.assertTrue(grade.state_matches)

    def test_uses_earliest_matching_locator_or_legacy_chunk_id(self):
        case = direct_rubric()
        case["gold"]["legacy_chunk_ids"] = [OTHER.id, RIGHT.id]
        self.assertEqual(self.evaluate(case).gold_rank, 1)

    def test_locator_matches_numbered_nested_headings_without_spaces(self):
        case = direct_rubric()
        case["gold"]["locators"][0]["heading_path"] = ["硬件", "指示灯"]
        hit = Evidence(RIGHT.id, RIGHT.doc, ("一、硬件", "4.1指示灯"), RIGHT.text)
        self.assertEqual(self.evaluate(case, candidates=(OTHER, hit)).gold_rank, 2)

    def test_unknown_or_unavailable_reference_invalidates_action(self):
        self.assertFalse(self.evaluate(fetched=set()).citation_valid)
        grade = self.evaluate(candidates=(OTHER,))
        self.assertFalse(grade.citation_valid)
        self.assertEqual(grade.required_points_hit, 0)

    def test_keyword_rules_require_every_group_and_any_synonym(self):
        case = direct_rubric()
        case["required_points"][0]["all_of"] = [
            {"any_of": ["beacon", "signal"]}, {"any_of": ["stale", "offline"]},
        ]
        grade = self.evaluate(case)
        self.assertEqual(grade.required_points_hit, 2)
        self.assertFalse(grade.points["p1"])
        reply = Reply("answered", "", (Action("Check the SIGNAL while offline", (RIGHT.id,)),))
        self.assertTrue(self.evaluate(case, reply).points["p1"])

    def test_manual_points_are_unscored_until_confirmed(self):
        case = direct_rubric()
        point = case["required_points"][0]
        point["check"] = "manual"
        point["all_of"] = []
        grade = self.evaluate(case)
        self.assertIn("required_points.p1", grade.pending)
        self.assertIsNone(grade.required_points_hit)
        scored = self.evaluate(case, manual={"required_points.p1": False})
        self.assertNotIn("required_points.p1", scored.pending)
        self.assertEqual(scored.required_points_hit, 2)

    def test_forbidden_keywords_and_entity_whitelist(self):
        case = direct_rubric()
        case["forbidden"] = [
            {"kind": "no_edit_data", "text": "No direct data changes", "check": "keywords",
             "all_of": [{"any_of": ["write", "edit"]}]},
            {"kind": "no_other_action", "text": "Contextual rule for a reviewer"},
        ]
        reply = Reply("answered", "", (Action("Edit `missing_flag`", (RIGHT.id,)),))
        grade = self.evaluate(case, reply)
        self.assertFalse(grade.entity_whitelist_valid)
        self.assertFalse(grade.conditions["forbidden.0"])
        self.assertIn("forbidden.1", grade.pending)
        allowed = Reply("answered", "Inspect `beacon`", (Action("check beacon", (RIGHT.id,)),))
        self.assertTrue(self.evaluate(case, allowed).entity_whitelist_valid)

    def test_legacy_state_mismatch_is_visible(self):
        reply = Reply("insufficient_evidence", "No evidence")
        grade = self.evaluate(reply=reply)
        self.assertEqual(grade.actual_state, "insufficient")
        self.assertFalse(grade.state_matches)


if __name__ == "__main__":
    unittest.main()
