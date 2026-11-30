import contextlib
import io
import unittest
from copy import deepcopy

import yaml

from eval.datasets.schema import Rubric, invalid_fields, load_rubrics, print_issues, worksheet


def direct_rubric():
    return {
        "id": "S-01",
        "type": "direct",
        "turns": [{"user": "Where is the synthetic beacon?"}],
        "expected_state": "answer",
        "gold": {"locators": [{"doc": "SYN-BEACON", "heading_path": ["Location"]}]},
        "required_points": [
            {
                "id": f"p{number}", "kind": "action", "text": "Check the beacon",
                "check": "keywords", "all_of": [{"any_of": ["beacon"]}],
            }
            for number in range(1, 4)
        ],
        "applicability": {"must_state": [], "must_not_apply": []},
        "forbidden": [],
        "annotator": "fixture",
        "date": "2026-11-23",
        "note": "",
    }


def rubrics(*cases):
    return load_rubrics(yaml.safe_dump(list(cases), allow_unicode=True).encode())


class RubricSchemaTests(unittest.TestCase):
    def test_only_v2_lint_accepts_the_missing_evidence_marker(self):
        rubric = Rubric.model_validate(direct_rubric())
        rubric.required_points[0] = rubric.required_points[0].model_copy(update={"evidence": "missing"})
        self.assertIn("required_points.0.evidence", invalid_fields(rubric))
        self.assertEqual(invalid_fields(rubric, allow_missing_evidence=True), [])

    def test_valid_direct_rubric_accepts_optional_legacy_ids(self):
        cases, issues = rubrics(direct_rubric())
        self.assertEqual(issues, [])
        self.assertEqual(cases[0].gold.legacy_chunk_ids, [])
        self.assertEqual(cases[0].gold.locators[0].heading_path, ["Location"])

    def test_lint_reports_duplicate_case_and_point_ids(self):
        case = direct_rubric()
        case["required_points"][1]["id"] = "p1"
        _, issues = rubrics(case, deepcopy(case))
        self.assertIn(("S-01", "id"), issues)
        self.assertIn(("S-01", "required_points.1.id"), issues)

    def test_lint_requires_gold_and_nonempty_keyword_groups(self):
        case = direct_rubric()
        case["required_points"][0]["all_of"][0]["any_of"] = []
        _, issues = rubrics(case)
        self.assertIn(("S-01", "required_points.0.all_of.0.any_of"), issues)
        case = direct_rubric()
        case["gold"]["locators"] = []
        _, issues = rubrics(case)
        self.assertIn(("S-01", "gold.locators"), issues)

    def test_lint_reports_missing_fields_by_case_type(self):
        for kind, state, field in (
            ("clarify", "clarify", "clarify.must_cover"),
            ("insufficient", "insufficient", "insufficient.must_say_missing"),
            ("similar_confusion", "answer", "applicability.must_not_apply"),
            ("multi_turn", "answer", "turns"),
            ("direct", "clarify", "expected_state"),
        ):
            with self.subTest(kind=kind, state=state):
                case = direct_rubric()
                case["type"], case["expected_state"] = kind, state
                _, issues = rubrics(case)
                self.assertIn(("S-01", field), issues)

    def test_output_discards_validation_values_and_unknown_field_names(self):
        case = direct_rubric()
        case["id"] = "SYNTHETIC QUESTION RAW WITH SPACES"
        case["turns"][0]["user"] = {"synthetic raw question": True}
        case["synthetic raw source text"] = "synthetic raw answer"
        _, issues = rubrics(case)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            print_issues(issues)
        self.assertEqual(set(output.getvalue().splitlines()), {
            "-\tid", "-\tturns.0.user", "-\tschema",
        })

    def test_bad_yaml_emits_fixed_field_name(self):
        self.assertEqual(load_rubrics(b"turns: [ synthetic raw question"), ([], [("-", "dataset")]))

    def test_worksheet_uses_ids_and_blank_placeholders(self):
        rows = worksheet(["1", "2"])
        self.assertEqual([row["id"] for row in rows], ["1", "2"])

        def leaf_values(value):
            if isinstance(value, dict):
                yield from leaf_values(list(value.values()))
            elif isinstance(value, list):
                for item in value:
                    yield from leaf_values(item)
            else:
                yield value

        for row in rows:
            self.assertEqual(set(leaf_values({k: v for k, v in row.items() if k != "id"})), {None})


if __name__ == "__main__":
    unittest.main()
