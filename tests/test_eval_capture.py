import contextlib
import io
import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts import evaluate
from test_eval_provenance import PROVENANCE
from test_eval_schema import direct_rubric


CANDIDATE = {
    "chunk_id": "00000000-0000-4000-8000-000000000001",
    "case_id": "SYN-BEACON", "section": "Location", "text": "SYNTHETIC_PRIVATE_SOURCE beacon",
}
REPLY = {
    "status": "answered", "message": "SYNTHETIC_PRIVATE_ANSWER", "missing_information": [],
    "checks": [{"action": "Check the beacon", "source_ids": [CANDIDATE["chunk_id"]]}],
    "candidates": [CANDIDATE],
}


def fake_call(base_url, path, payload=None):
    bodies = {"/retrieve": [CANDIDATE], "/ask": REPLY, f"/sources/{CANDIDATE['chunk_id']}": CANDIDATE}
    return {"status": 200, "body": bodies[path], "elapsed_ms": 10}


class CaptureTests(unittest.TestCase):
    def test_three_runs_keep_raw_in_full_and_hash_in_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rubric = root / "synthetic.yaml"
            rubric.write_text(yaml.safe_dump([direct_rubric()]), encoding="utf-8")
            provenance = root / "provenance.json"
            provenance.write_text(json.dumps(PROVENANCE), encoding="utf-8")
            options = ["--rubric", str(rubric), "--output", str(root)]
            with patch.object(evaluate, "call", side_effect=fake_call) as service:
                self.assertEqual(evaluate.main(["collect", *options, "--repeat", "3", "--provenance", str(provenance)]), 0)
            self.assertEqual(service.call_count, 9)
            private = root / "full" / "synthetic"
            content = (private / "capture.json").read_text(encoding="utf-8")
            self.assertIn("SYNTHETIC_PRIVATE_ANSWER", content)
            self.assertIn("SYNTHETIC_PRIVATE_SOURCE", content)
            self.assertIn("Where is the synthetic beacon?", content)

            public = root / "summary" / "synthetic.json"
            summary_text = public.read_text(encoding="utf-8")
            self.assertNotIn("PRIVATE", summary_text)
            self.assertNotIn("beacon", summary_text)
            summary = json.loads(summary_text)
            self.assertEqual(summary["rubric_sha256"], sha256(rubric.read_bytes()).hexdigest())
            self.assertEqual(summary["dataset"], "dev-synthetic")
            self.assertEqual({field: summary[field] for field in PROVENANCE}, PROVENANCE)
            self.assertRegex(summary["run_date"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertEqual(len(summary["runs"]), 3)
            first = summary["runs"][0][0]
            self.assertIsNone(first["required_points_hit"])
            self.assertEqual(first["gold_rank"], 1)

            manual = private / "manual.yaml"
            responses = yaml.safe_load(manual.read_bytes())
            for run in responses.values():
                self.assertEqual(run, {"S-01": {"checks.0.supported": None}})
                run["S-01"]["checks.0.supported"] = True
            manual.write_text(yaml.safe_dump(responses), encoding="utf-8")
            with patch.object(evaluate, "call") as service:
                self.assertEqual(evaluate.main(["finalize", *options]), 0)
                service.assert_not_called()
            finalized = json.loads(public.read_text(encoding="utf-8"))
            self.assertEqual([row[0]["required_points_hit"] for row in finalized["runs"]], [3, 3, 3])
            self.assertEqual({key: value for key, value in finalized.items() if key != "runs"},
                             {key: value for key, value in summary.items() if key != "runs"})

            responses[2]["S-01"]["checks.0.supported"] = False
            manual.write_text(yaml.safe_dump(responses), encoding="utf-8")
            self.assertEqual(evaluate.main(["finalize", *options]), 0)
            findings = json.loads((private / "findings.json").read_bytes())
            self.assertIn({"id": "S-01", "run": 2, "field": "checks.0.supported", "result": "failed"},
                          findings["findings"])

    def test_multi_turn_uses_original_context_and_final_candidates(self):
        case = direct_rubric()
        case["type"] = "multi_turn"
        case["turns"].append({"user": "The silver one"})
        with patch.object(evaluate, "call", side_effect=fake_call) as service:
            observation = evaluate.capture("http://unused", evaluate.Rubric.model_validate(case))
        self.assertEqual(service.call_args_list[1].args[2], {
            "question": "The silver one", "context": ["Where is the synthetic beacon?"],
        })
        self.assertEqual(evaluate.score(evaluate.Rubric.model_validate(case), observation, {}).gold_rank, 1)

    def test_long_conversation_replays_the_legacy_page_context_window(self):
        case = direct_rubric()
        case["type"] = "multi_turn"
        case["turns"].extend({"user": f"Turn {index}"} for index in range(1, 8))
        with patch.object(evaluate, "call", side_effect=fake_call) as service:
            evaluate.capture("http://unused", evaluate.Rubric.model_validate(case))
        final_question = service.call_args_list[-2].args[2]
        self.assertEqual(final_question, {
            "question": "Turn 7", "context": [case["turns"][0]["user"], "Turn 3", "Turn 4", "Turn 5", "Turn 6"],
        })

    def test_changed_rubric_requires_new_capture_and_redacts_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            case = direct_rubric()
            rubric = root / "synthetic.yaml"
            rubric.write_text(yaml.safe_dump([case]), encoding="utf-8")
            provenance = root / "provenance.json"
            provenance.write_text(json.dumps(PROVENANCE), encoding="utf-8")
            options = ["--rubric", str(rubric), "--output", str(root)]
            with patch.object(evaluate, "call", side_effect=fake_call):
                self.assertEqual(evaluate.main(["collect", *options, "--provenance", str(provenance)]), 0)
            case["note"] = "SYNTHETIC_PRIVATE_NOTE"
            rubric.write_text(yaml.safe_dump([case]), encoding="utf-8")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(evaluate.main(["finalize", *options]), 1)
            self.assertEqual(output.getvalue(), "-\trubric_sha256\n")

    def test_collector_rejects_incomplete_provenance_before_requesting_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            provenance = root / "provenance.json"
            provenance.write_text(json.dumps({"sut_commit": PROVENANCE["sut_commit"]}), encoding="utf-8")
            options = ["--rubric", str(root / "unused.yaml"), "--output", str(root), "--provenance", str(provenance)]
            output = io.StringIO()
            with patch.object(evaluate, "call") as service, contextlib.redirect_stdout(output):
                self.assertEqual(evaluate.main(["collect", *options]), 1)
            self.assertEqual(output.getvalue(), "-\tprovenance\n")
            service.assert_not_called()

    def test_missing_evidence_point_is_excluded_from_counts_and_review(self):
        rubric = evaluate.Rubric.model_validate(direct_rubric())
        point = rubric.required_points[-1].model_copy(update={"check": "manual", "evidence": "missing"})
        rubric.required_points[-1] = point
        with patch.object(evaluate, "call", side_effect=fake_call):
            observation = evaluate.capture("http://unused", rubric)
        grade = evaluate.score(rubric, observation, {"checks.0.supported": True})
        row = evaluate.summary_row(rubric, observation, grade, [])
        self.assertEqual((row["required_points_hit"], row["required_points_total"]), (2, 2))
        self.assertNotIn(f"required_points.{point.id}", grade.pending)


if __name__ == "__main__":
    unittest.main()
