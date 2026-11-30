import unittest

from pydantic import ValidationError

from eval.provenance import Provenance, Trace, from_compose


PROVENANCE = {
    "sut_commit": "1" * 40,
    "eval_tool_commit": "2" * 40,
    "config_sha256": "3" * 64,
    "embedding_model": "synthetic-embedding",
    "generation_model": "synthetic-generation",
}


def compose_config(timeout="30", credential="test-only"):
    return {"services": {
        "app": {"environment": {
            "RAG_CHAT_MODEL": PROVENANCE["generation_model"],
            "RAG_EMBEDDING_MODEL": PROVENANCE["embedding_model"],
            "RAG_TIMEOUT_SECONDS": timeout,
            "RAG_CHAT_API_KEY": credential,
        }},
        "db": {"image": "synthetic-db", "environment": {"POSTGRES_PASSWORD": credential}},
    }}


class ProvenanceTests(unittest.TestCase):
    def test_compose_hash_tracks_settings_and_ignores_secret_rotation(self):
        commits = {key: PROVENANCE[key] for key in ("sut_commit", "eval_tool_commit")}
        provenance = from_compose(compose_config(), **commits)
        self.assertEqual(provenance.embedding_model, PROVENANCE["embedding_model"])
        self.assertEqual(provenance.generation_model, PROVENANCE["generation_model"])
        self.assertEqual(provenance, from_compose(compose_config(credential="rotated"), **commits))
        self.assertNotEqual(provenance.config_sha256, from_compose(compose_config(timeout="45"), **commits).config_sha256)
        self.assertNotIn("test-only", provenance.model_dump_json())

    def test_validation_rejects_missing_trace_fields_and_unknown_keys(self):
        trace = {**PROVENANCE, "run_date": "2026-11-23", "rubric_sha256": "a" * 64,
                 "dataset": "dev-synthetic", "suite": None}
        self.assertEqual(Trace.model_validate(trace).model_dump(), trace)
        for field in trace:
            with self.subTest(field=field), self.assertRaises(ValidationError):
                Trace.model_validate({key: value for key, value in trace.items() if key != field})
        with self.assertRaises(ValidationError):
            Provenance.model_validate({**PROVENANCE, "question": "synthetic-only"})
        with self.assertRaises(ValidationError):
            Trace.model_validate({**trace, "run_date": "2026-02-30"})


if __name__ == "__main__":
    unittest.main()
