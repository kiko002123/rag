import contextlib
import io
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import yaml

from eval import p6a
from scripts import evaluate
from test_eval_capture import REPLY, fake_call
from test_eval_provenance import PROVENANCE
from test_eval_schema import direct_rubric


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic" / "p6a"
BASELINE_FILE = FIXTURES / "test-baseline.json"
CURRENT_FILE = FIXTURES / "test-current.json"
SNAPSHOT = "b" * 64


class CompareTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.baseline = json.loads(BASELINE_FILE.read_bytes())
        self.current = json.loads(CURRENT_FILE.read_bytes())

    def compare(self, scope="test"):
        baseline, current = self.root / "baseline.json", self.root / "current.json"
        baseline.write_text(json.dumps(self.baseline), encoding="utf-8")
        current.write_text(json.dumps(self.current), encoding="utf-8")
        return self.invoke(scope, baseline, current)

    def invoke(self, scope, baseline, current):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = p6a.main(["--scope", scope, "--baseline", str(baseline), "--current", str(current)])
        return code, json.loads(output.getvalue())

    def test_independent_synthetic_summaries_pass(self):
        code, result = self.invoke("test", BASELINE_FILE, CURRENT_FILE)
        self.assertEqual((code, result["status"]), (0, "passed"))
        self.assertEqual(result["metrics"]["delta"]["state_correct"], 1)
        self.assertEqual(result["regressions"], [])
        self.assertEqual(result["hard_checks"], [])

    def test_accepts_both_dev_sets_only_in_their_own_pairs(self):
        for dataset in ("dev-synthetic", "dev-real-v2"):
            with self.subTest(dataset=dataset):
                self.baseline["dataset"] = self.current["dataset"] = dataset
                code, result = self.compare("dev")
                self.assertEqual((code, result["dataset"], result["status"]), (0, dataset, "passed"))
        self.baseline["dataset"] = "dev-synthetic"
        code, result = self.compare("dev")
        self.assertEqual((code, result["input_issues"]), (2, [{"field": "dataset", "reason": "mismatch"}]))

    def test_refuses_to_mix_dev_and_independent_test(self):
        self.current["dataset"] = "dev-synthetic"
        for scope, wrong_side in (("test", "current"), ("dev", "baseline")):
            with self.subTest(scope=scope):
                code, result = self.compare(scope)
                self.assertEqual((code, result["status"]), (2, "invalid_input"))
                self.assertEqual(result["input_issues"], [
                    {"side": wrong_side, "field": "dataset", "reason": "wrong_scope"},
                ])
                self.assertNotIn("metrics", result)

    def test_requires_same_rubric_snapshot_tool_and_denominators(self):
        self.current["rubric_sha256"] = "0" * 64
        self.current["snapshot_sha256"] = "1" * 64
        self.current["eval_tool_commit"] = "2" * 40
        self.current["counts"]["observations"] += 1
        self.current["counts"]["required_points_total"] += 1
        code, result = self.compare()
        self.assertEqual(code, 2)
        self.assertEqual({item["field"] for item in result["input_issues"]}, {
            "rubric_sha256", "snapshot_sha256", "eval_tool_commit",
            "counts.observations", "counts.required_points_total",
        })

    def test_reports_a_rank_regression(self):
        self.current["counts"]["evidence_rank_1"] = 0
        code, result = self.compare()
        self.assertEqual((code, result["status"]), (1, "regressed"))
        self.assertEqual(result["regressions"], [
            {"field": "evidence_rank_1", "baseline": 1, "current": 0},
        ])

    def test_invalid_citation_fails_even_with_improved_metrics_and_same_baseline_defect(self):
        self.baseline["counts"]["citation_invalid"] = self.current["counts"]["citation_invalid"] = 1
        code, result = self.compare()
        self.assertEqual((code, result["status"]), (1, "hard_check_failed"))
        self.assertEqual(result["regressions"], [])
        self.assertEqual(result["hard_checks"], [
            {"side": side, "field": "citation_invalid", "observations": 1}
            for side in ("baseline", "current")
        ])

    def test_entity_failure_and_quality_regression_are_both_reported(self):
        self.current["counts"]["entity_whitelist_invalid"] = 1
        self.current["counts"]["required_points_hit"] = 5
        code, result = self.compare()
        self.assertEqual((code, result["status"]), (1, "hard_check_failed"))
        self.assertEqual(result["hard_checks"], [
            {"side": "current", "field": "entity_whitelist_invalid", "observations": 1},
        ])
        self.assertEqual(result["regressions"], [
            {"field": "required_points_hit", "baseline": 7, "current": 5},
        ])

    def test_input_contract_rejects_per_question_data_and_missing_or_impossible_counts(self):
        examples = (
            {**self.current, "runs": [{"question": "SYNTHETIC_PRIVATE_TEXT"}]},
            {**self.current, "counts": {**self.current["counts"], "answer": "SYNTHETIC_PRIVATE_TEXT"}},
            {**self.current, "counts": {key: value for key, value in self.current["counts"].items()
                                        if key != "entity_whitelist_invalid"}},
            {**self.current, "counts": {**self.current["counts"], "answerable": 1}},
            {**self.current, "counts": {**self.current["counts"], "citation_invalid": False}},
            {**self.current, "repeats": 3},
        )
        for example in examples:
            with self.subTest(example=example):
                self.current = example
                code, result = self.compare()
                self.assertEqual((code, result["status"]), (2, "invalid_input"))
                self.assertNotIn("SYNTHETIC_PRIVATE_TEXT", json.dumps(result))

    def test_rejects_duplicates_even_when_a_later_value_would_validate(self):
        current = self.root / "current.json"
        current.write_text('{"dataset": "SYNTHETIC_PRIVATE_TEXT", ' + json.dumps(self.current)[1:], encoding="utf-8")
        code, result = self.invoke("test", BASELINE_FILE, current)
        self.assertEqual((code, result["status"]), (2, "invalid_input"))
        self.assertNotIn("SYNTHETIC_PRIVATE_TEXT", json.dumps(result))


class DevSummaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        rubric = self.root / "synthetic.yaml"
        rubric.write_text(yaml.safe_dump([direct_rubric()]), encoding="utf-8")
        self.options = ["--rubric", str(rubric), "--output", str(self.root)]
        self.provenance = self.root / "provenance.json"
        self.provenance.write_text(json.dumps(PROVENANCE), encoding="utf-8")
        self.manual = self.root / "full" / "synthetic" / "manual.yaml"
        self.summary = self.root / "summary" / "p6a" / "synthetic.json"
        self.finalize = ["finalize", *self.options, "--p6a-snapshot-sha256", SNAPSHOT]

    def collect(self, service, repeats="1"):
        with patch.object(evaluate, "call", side_effect=service):
            self.assertEqual(evaluate.main([
                "collect", *self.options, "--repeat", repeats, "--provenance", str(self.provenance),
            ]), 0)

    def test_finalized_dev_summary_uses_all_rounds_and_omits_per_question_data(self):
        def service(base_url, path, payload=None):
            result = fake_call(base_url, path, payload)
            if path == "/ask":
                result["body"] = {**REPLY, "message": "The beacon is available."}
            return result

        self.collect(service, repeats="3")
        with contextlib.redirect_stdout(io.StringIO()), patch.object(evaluate, "call") as service:
            self.assertEqual(evaluate.main(self.finalize), 1)
            self.assertFalse(self.summary.exists())
            sheet = yaml.safe_load(self.manual.read_bytes())
            for round_reviews in sheet.values():
                round_reviews["S-01"]["checks.0.supported"] = True
            self.manual.write_text(yaml.safe_dump(sheet), encoding="utf-8")
            self.assertEqual(evaluate.main(self.finalize), 0)
            service.assert_not_called()
        result = json.loads(self.summary.read_bytes())
        self.assertEqual((result["dataset"], result["snapshot_sha256"], result["repeats"]), (
            "dev-synthetic", SNAPSHOT, 3,
        ))
        self.assertEqual(result["counts"], {
            "observations": 3, "answerable": 3, "state_correct": 3, "evidence_rank_1": 3,
            "evidence_top_3": 3, "required_points_hit": 9, "required_points_total": 9,
            "citation_invalid": 0, "entity_whitelist_invalid": 0,
        })
        self.assertNotIn("runs", result)
        self.assertNotIn("SYNTHETIC_PRIVATE", self.summary.read_text(encoding="utf-8"))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(evaluate.main(self.finalize), 1)
        self.assertIn("p6a_summary_exists", output.getvalue())
        self.assertEqual(json.loads(self.summary.read_bytes()), result)

    def test_incomplete_capture_cannot_publish_a_dev_aggregate(self):
        def service(base_url, path, payload=None):
            if path == "/retrieve":
                return {"status": 503, "body": None, "elapsed_ms": 10}
            return fake_call(base_url, path, payload)

        with contextlib.redirect_stdout(io.StringIO()), patch.object(evaluate, "call", side_effect=service):
            self.assertEqual(evaluate.main([
                "collect", *self.options, "--provenance", str(self.provenance),
            ]), 1)
        sheet = {1: {"S-01": {"checks.0.supported": True}}}
        self.manual.write_text(yaml.safe_dump(sheet), encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(evaluate.main(self.finalize), 1)
        self.assertIn("p6a_request_failed", output.getvalue())
        self.assertFalse(self.summary.exists())

    def test_dev_export_preserves_citation_and_entity_failures_from_the_judge(self):
        faulty = deepcopy(REPLY)
        faulty["message"] = "Check `unlisted_register`."
        faulty["checks"][0]["source_ids"] = ["00000000-0000-4000-8000-000000000099"]

        def service(base_url, path, payload=None):
            result = fake_call(base_url, path, payload)
            if path == "/ask":
                result["body"] = faulty
            return result

        self.collect(service)
        self.assertEqual(evaluate.main(self.finalize), 0)
        counts = json.loads(self.summary.read_bytes())["counts"]
        self.assertEqual((counts["citation_invalid"], counts["entity_whitelist_invalid"]), (1, 1))

    def test_historical_export_is_rejected_before_resolving_rubric(self):
        with contextlib.redirect_stdout(io.StringIO()), patch.object(evaluate, "real_rubric") as rubric:
            self.assertEqual(evaluate.main([
                "finalize", "--real-suite", "original", "--output", str(self.root), "--p6a-snapshot-sha256", SNAPSHOT,
            ]), 1)
            rubric.assert_not_called()


if __name__ == "__main__":
    unittest.main()
