import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from eval.datasets.paths import HISTORICAL_SUITES, PILOT_BASELINE_COMMIT
from scripts import p0_workflow
from eval.judges.rule_judge import Grade
from scripts.evaluate import evaluation_findings


class HistoricalWorkflowTests(unittest.TestCase):
    def setUp(self):
        private = TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name)
        self.baseline = self.root / "baseline"
        self.current = self.root / "current"
        self.output = self.root / "handoff"

    def write_run(self, folder, *, baseline, rank=1, snapshot="sample-original", extra=False):
        (folder / "summary").mkdir(parents=True)
        p0_workflow.write_json(folder / "snapshot-ids.json", {
            "original": snapshot,
            "expanded": "sample-expanded",
        })
        for suite in HISTORICAL_SUITES:
            rows = [
                {
                    "id": str(number), "type": "direct", "expected_state": "answer", "actual_state": "answer",
                    "gold_rank": rank, "citation_valid": True, "required_points_hit": 3,
                    "required_points_total": 3, "elapsed_ms": 100, "failure_category": None,
                }
                for number in range(1, 10)
            ]
            if extra:
                rows[0]["question"] = "fixture must stay private"
            result = {
                "sut_commit": PILOT_BASELINE_COMMIT if baseline else "a" * 40,
                "eval_tool_commit": "b" * 40, "config_sha256": "c" * 64,
                "embedding_model": "synthetic-embedding", "generation_model": "synthetic-chat",
                "run_date": "2026-11-26", "rubric_sha256": "d" * 64,
                "dataset": "baseline-historical", "suite": suite, "runs": [rows] * (3 if baseline else 1),
            }
            p0_workflow.write_json(folder / "summary" / f"{suite}.json", result)

    def run_handoff(self, *extra):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            return p0_workflow.main([
                "handoff", "--baseline", str(self.baseline), "--output", str(self.output), *extra,
            ])

    def test_handoff_exports_only_allowlisted_summaries_and_requires_signoff(self):
        self.write_run(self.baseline, baseline=True)
        self.write_run(self.current, baseline=False)
        (self.baseline / "private.txt").write_text("fixture must stay private", encoding="utf-8")
        self.assertEqual(self.run_handoff("--current", str(self.current)), 0)
        files = {file.relative_to(self.output).as_posix() for file in self.output.rglob("*.json")}
        self.assertEqual(files, {"report.json", "baseline/original.json", "baseline/expanded.json",
                                 "current/original.json", "current/expanded.json"})
        report = json.loads((self.output / "report.json").read_bytes())
        self.assertEqual(report["compare"], "passed")
        self.assertEqual(report["p0_signoff"], "owner_review_required")

    def test_rank_regression_exports_a_report_but_exits_nonzero(self):
        self.write_run(self.baseline, baseline=True)
        self.write_run(self.current, baseline=False, rank=2)
        self.assertEqual(self.run_handoff("--current", str(self.current)), 1)
        report = json.loads((self.output / "report.json").read_bytes())
        self.assertEqual(report["compare"], "failed")
        self.assertIn({"id": "1", "field": "gold_rank", "result": "failed"},
                      report["comparison_findings"]["original"])

    def test_wrong_snapshot_or_unexpected_text_never_creates_a_handoff(self):
        self.write_run(self.baseline, baseline=True)
        self.write_run(self.current, baseline=False, snapshot="different", extra=True)
        self.assertEqual(self.run_handoff("--current", str(self.current)), 1)
        self.assertFalse(self.output.exists())
        (self.current / "snapshot-ids.json").write_text(
            '{"original":"sample-original","expanded":"sample-expanded"}', encoding="utf-8",
        )
        self.assertEqual(self.run_handoff("--current", str(self.current)), 1)
        self.assertFalse(self.output.exists())

    def test_collect_lints_both_groups_before_using_the_local_instances(self):
        provenance = self.root / "provenance.json"
        p0_workflow.write_json(provenance, {
            "sut_commit": PILOT_BASELINE_COMMIT, "eval_tool_commit": "b" * 40,
            "config_sha256": "c" * 64, "embedding_model": "fake-vector", "generation_model": "fake-chat",
        })
        args = ["collect", "--kind", "baseline", "--run-dir", str(self.baseline)]
        for port, suite in enumerate(HISTORICAL_SUITES, start=18081):
            args.extend([f"--{suite}-url", f"http://127.0.0.1:{port}", f"--{suite}-provenance",
                         str(provenance), f"--{suite}-snapshot", f"synthetic-{suite}"])
        with patch.object(p0_workflow, "run_module", return_value=0) as runner:
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(p0_workflow.main(args), 1)
                runner.assert_not_called()
                self.assertEqual(p0_workflow.main([*args, "--authorized"]), 0)
        calls = [call.args for call in runner.call_args_list]
        self.assertEqual(calls[:2], [
            ("eval.datasets", "lint", "--real-suite", "original"),
            ("eval.datasets", "lint", "--real-suite", "expanded"),
        ])
        self.assertEqual([entry[:4] for entry in calls[2:]], [
            ("scripts.evaluate", "collect", "--real-suite", "original"),
            ("scripts.evaluate", "collect", "--real-suite", "expanded"),
        ])

    def test_failure_findings_include_fields_and_conclusions(self):
        grade = Grade("answer", True, 1, True, True, {"1": None}, {
            "checks.0.supported": False, "forbidden.0": False, "forbidden.1": True,
        })
        self.assertEqual(evaluation_findings(grade, [], "answer"), [
            ("required_points.1", "pending"), ("checks.0.supported", "failed"), ("forbidden.0", "failed"),
        ])
