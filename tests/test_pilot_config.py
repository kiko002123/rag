import unittest
from unittest.mock import patch

import yaml

from app.pilot_config import CONFIG, ROOT, check_embedding_dimension
from app.settings import Settings


class PilotConfigTests(unittest.TestCase):
    def test_default_values_and_dimension_are_preserved(self):
        self.assertEqual(check_embedding_dimension(), 512)
        self.assertEqual(CONFIG["retrieval"]["top_k"], 3)
        self.assertEqual(CONFIG["api"]["question_max_chars"], 1000)
        self.assertEqual(CONFIG["api"]["context_max_messages"], 5)
        self.assertEqual(CONFIG["retrieval"]["context_max_chars"], 300)
        self.assertEqual(CONFIG["word"]["max_chunk_chars"], 1600)

    def test_dimension_mismatch_fails_settings_and_standalone_check(self):
        details = {
            "postgres_password": "local-test", "chat_base_url": "http://test.invalid", "chat_api_key": "local-test",
            "embedding_base_url": "http://test.invalid", "embedding_api_key": "local-test",
        }
        with self.assertRaisesRegex(ValueError, "512"):
            Settings(**details, embedding_dimensions="768")
        with patch.dict(CONFIG["embedding"], {"dim": 768}):
            with self.assertRaisesRegex(ValueError, r"embedding\.dim=768.*vector\(512\)"):
                check_embedding_dimension("512")
            with self.assertRaisesRegex(ValueError, r"vector\(512\)"):
                Settings(**details, embedding_dimensions="512")

    def test_compose_defaults_keep_the_same_runtime_values(self):
        compose = yaml.safe_load((ROOT / "config" / "compose.yaml").read_bytes())["services"]
        for variable, expected in {
            "RAG_CHAT_MODEL": CONFIG["chat"]["model"],
            "RAG_EMBEDDING_MODEL": CONFIG["embedding"]["model"],
            "RAG_EMBEDDING_DIMENSIONS": CONFIG["embedding"]["dim"],
            "RAG_TIMEOUT_SECONDS": CONFIG["provider"]["timeout_seconds"],
        }.items():
            self.assertEqual(compose["app"]["environment"][variable], f"${{{variable}:-{expected}}}")
        healthcheck = compose["db"]["healthcheck"]
        self.assertEqual((healthcheck["interval"], healthcheck["timeout"], healthcheck["retries"]), ("3s", "3s", 20))


if __name__ == "__main__":
    unittest.main()
