import ast
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from app import api
from app.word import parse_word
from scripts.smoke import make_fixture


ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode()).hexdigest()


class ProviderContractTests(unittest.TestCase):
    def test_public_openapi_matches_p0(self):
        self.assertEqual(digest(api.app.openapi()), "cb1d7653754b2d790549b5a413252bc77edd5de4e99de31ecac5d781b6c63833")

    def test_synthetic_word_chunks_match_p0(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "SYN-001.docx"
            make_fixture(source)
            chunks = [{"text": item.page_content, "metadata": item.metadata} for item in parse_word(source)]
        self.assertEqual(len(chunks), 5)
        self.assertEqual(digest(chunks), "d7a4629fe82560a8ca6f32d9743bb81b69a1f66dffb0b028bb8bf9f536ba8f6d")

    def test_langchain_is_confined_to_provider_adapters(self):
        protected = [ROOT / "app", *(ROOT / "src" / "kb" / name for name in ("domain", "retrieval", "answering"))]
        violations = []
        for directory in protected:
            for path in directory.rglob("*.py"):
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
                    if isinstance(node, ast.Import):
                        names = [item.name for item in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        names = [node.module or ""]
                    else:
                        continue
                    if any(name.split(".")[0].startswith("langchain") for name in names):
                        violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
