import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.word import parse_word
from eval.datasets.schema import load_rubrics
from eval.judges.rule_judge import Evidence, correct_rank
from scripts import expanded_cases


DATASET = Path(__file__).resolve().parents[1] / "eval" / "datasets" / "dev-synthetic.yaml"


class SyntheticRegressionTests(unittest.TestCase):
    def test_synthetic_regression_locations_match_generated_word_documents(self):
        cases, issues = load_rubrics(DATASET.read_bytes())
        self.assertEqual(issues, [])
        self.assertEqual({case.id for case in cases}, {source[0] for source in expanded_cases.CASES})
        with tempfile.TemporaryDirectory() as directory:
            with patch("sys.argv", ["expanded_cases", directory]), contextlib.redirect_stdout(io.StringIO()):
                expanded_cases.main()
            for case in cases:
                with self.subTest(case=case.id):
                    documents = parse_word(Path(directory) / f"{case.id}.docx")
                    chunks = [Evidence(str(index), doc.metadata["case_id"],
                                       tuple(doc.metadata["section"].split(" / ")), doc.page_content)
                              for index, doc in enumerate(documents)]
                    self.assertEqual(correct_rank(case, chunks), 1)


if __name__ == "__main__":
    unittest.main()
