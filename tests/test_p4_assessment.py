import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import yaml
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import create_app, validate_assessment_mode
from app.pilot_config import ROOT, check_embedding_dimension
from src.kb.cli import execute, parse_args
from src.kb.connectors import ConnectorError
from src.kb.postgres_sync import database_url
from test_p3_postgres import write_case
from test_p4_postgres import Models


class P4AssessmentOptionsTests(unittest.TestCase):
    def test_approved_provider_is_rejected_outside_postgres_mode(self):
        args = parse_args(["sync", "--sources", "sources.yaml", "--source", "managed", "--p3", "--dry-run",
                           "--approved-provider"])
        with patch("src.kb.cli.load_policies", return_value={"managed": SimpleNamespace(type="local_folder")}), \
             patch("src.kb.cli.Settings") as settings, \
             self.assertRaisesRegex(ConnectorError, "p3_options_require_matching_mode"):
            execute(args)
        settings.assert_not_called()

    def test_approved_mode_needs_an_explicit_compatible_profile(self):
        for profile, mode, replay in ((None, "approved", None), ("rerank", "approved", None),
                                      ("vector", "approved", "replay.json"), ("hybrid", "unknown", None)):
            with self.subTest(profile=profile, mode=mode, replay=replay), self.assertRaises(ValueError):
                validate_assessment_mode(profile, mode, replay)
        self.assertEqual(validate_assessment_mode("vector", "approved", None), "approved")
        self.assertEqual(validate_assessment_mode("filtered", None, "replay.json"), "replay")


@unittest.skipUnless(os.environ.get("RAG_P3_TEST_DATABASE_URL"), "isolated PostgreSQL test DB not supplied")
class P4HolderPathTests(unittest.TestCase):
    def test_same_approved_provider_index_serves_both_profiles(self):
        location = os.environ["RAG_P3_TEST_DATABASE_URL"]
        asyncio.run(self.initialize(location), loop_factory=asyncio.SelectorEventLoop)
        model = "synthetic-holder-" + uuid4().hex
        dimension = check_embedding_dimension()
        models = Models(dimension)
        settings = SimpleNamespace(embedding_model=model, embedding_dimensions=str(dimension),
                                   embeddings=lambda: models, chat=lambda _: models)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            corpus = root / "word"
            corpus.mkdir()
            write_case(corpus / "HOLDER.docx", released=True, heading="核对步骤", body="核对试验记录 HTTP 413。")
            config = root / "sources.yaml"
            config.write_text(yaml.safe_dump({"sources": [{"id": model, "type": "local_folder", "path": "word",
                "doc_type": "case", "permission_mode": "all_visible", "confirmed_by": "synthetic holder"}]}),
                              encoding="utf-8")
            common = ["sync", "--p3", "--sources", str(config), "--source", model]
            ticket = execute(parse_args([*common, "--dry-run"]))["approval_id"]
            with patch("src.kb.cli.Settings", return_value=settings):
                result = execute(parse_args([*common, "--postgres-test", "--approved-provider", "--approve", ticket]))
            self.assertEqual(result["sync"]["active_blocks"], 1)

            for profile in ("vector", "hybrid"):
                with self.subTest(profile=profile), patch("app.api.Settings", return_value=settings), \
                     patch("app.api.os.environ", {"RAG_P3_TEST_DATABASE_URL": location,
                                                  "RAG_P4_TEST_PROFILE": profile,
                                                  "RAG_P4_TEST_PROVIDER": "approved"}):
                    asyncio.run(self.verify_routes(profile), loop_factory=asyncio.SelectorEventLoop)

    async def initialize(self, location):
        engine = create_async_engine(database_url(location), hide_parameters=True)
        try:
            async with engine.begin() as conn:
                if not await conn.scalar(text("SELECT to_regclass('rag_chunks') IS NOT NULL")):
                    for expression in (ROOT / "db" / "init.sql").read_text().split(";"):
                        if expression.strip():
                            await conn.execute(text(expression))
        finally:
            await engine.dispose()

    async def verify_routes(self, profile):
        app = create_app()
        async with app.router.lifespan_context(app):
            self.assertEqual(app.state.retrieval.profile, profile)
            self.assertIsNone(app.state.retrieval.reranker)
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline.test") as client:
                answered = await client.post("/ask", json={"question": "HTTP 413"})
                self.assertEqual(answered.status_code, 200, answered.text)
                citation, = answered.json()["checks"][0]["source_ids"]
                source = await client.get(f"/sources/{citation}")
                self.assertEqual((source.status_code, source.json()["case_id"]), (200, "HOLDER"))
