import asyncio
import os
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import create_app, lifespan
from app.settings import Settings
from src.kb.postgres_sync import database_url
from src.kb.providers.bailian import BailianRerankProvider
from src.kb.retrieval import HybridRetriever, load_retrieval
from test_p3_postgres import write_case
from test_p4 import Index
from test_p4_postgres import Models


class RetrievalLifespanTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_hybrid_and_configured_profiles_initialize_expected_index(self):
        base = dict(postgres_password="synthetic", chat_base_url="http://localhost/v1", chat_api_key="synthetic",
                    embedding_base_url="http://localhost/v1", embedding_api_key="synthetic")
        with patch.object(os, "environ", {}):
            self.assertEqual(Settings(**base).retrieval_profile, "hybrid")
            for profile in ("hybrid", "vector", "rerank", "filtered"):
                with self.subTest(profile=profile):
                    os.environ["RAG_RETRIEVAL_PROFILE"] = profile
                    settings = Settings(**base)
                    self.assertEqual(settings.retrieval_profile, profile)
                    connection = object()

                    @asynccontextmanager
                    async def begin():
                        yield connection

                    engine = SimpleNamespace(begin=begin, dispose=AsyncMock())
                    store = SimpleNamespace(vector_store=AsyncMock(), initialize_feedback=AsyncMock())
                    app = FastAPI()
                    with (patch("app.api.Settings", return_value=settings),
                          patch.object(Settings, "chat", return_value=object()),
                          patch.object(Settings, "reranking", return_value="reranker") as reranking,
                          patch("app.api.create_async_engine", return_value=engine),
                          patch("app.api.CaseStore", return_value=store),
                          patch("app.api.ensure_managed_schema", new_callable=AsyncMock) as schema,
                          patch("app.api.backfill_legacy_terms", new_callable=AsyncMock) as backfill):
                        async with lifespan(app):
                            if profile == "vector":
                                self.assertIsNone(app.state.retrieval)
                                store.vector_store.assert_awaited_once()
                                schema.assert_not_called()
                                backfill.assert_not_called()
                            else:
                                self.assertEqual(app.state.retrieval.profile, profile)
                                self.assertTrue(app.state.retrieval.index.include_legacy)
                                schema.assert_awaited_once_with(connection)
                                backfill.assert_awaited_once_with(connection, settings.embedding_model)
                                store.vector_store.assert_not_called()
                            self.assertEqual(reranking.call_count, int(profile in {"rerank", "filtered"}))
                    engine.dispose.assert_awaited_once()

    async def test_bailian_rerank_wire_format_without_network(self):
        def handle(request):
            self.assertEqual(request.headers["Authorization"], "Bearer synthetic")
            self.assertIn(b'"return_documents":false', request.content)
            self.assertIn(b'"documents":["first","second"]', request.content)
            return httpx.Response(200, json={"output": {"results": [{"index": 1, "relevance_score": 0.9}]}})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        provider = BailianRerankProvider(url="http://localhost/text-rerank", model="fixture", api_key="synthetic",
                                       timeout=1)
        with patch("src.kb.providers.bailian.httpx.AsyncClient", return_value=client):
            self.assertEqual(await provider.arerank("query", ["first", "second"]), [(1, 0.9)])

    async def test_rerank_timeout_keeps_rrf_order(self):
        def timeout(request):
            raise httpx.ReadTimeout("synthetic", request=request)

        client = httpx.AsyncClient(transport=httpx.MockTransport(timeout))
        provider = BailianRerankProvider(url="http://localhost/text-rerank", model="fixture", api_key="synthetic",
                                       timeout=1)
        retriever = HybridRetriever(Index(), load_retrieval(), "rerank", "fixture", provider)
        with patch("src.kb.providers.bailian.httpx.AsyncClient", return_value=client):
            result = await retriever.search("HTTP 413", [1.0])
        self.assertEqual([chunk.id for chunk in result.chunks], ["b", "a"])
        self.assertEqual(result.rerank_scores, {})


@unittest.skipUnless(os.environ.get("RAG_P3_TEST_DATABASE_URL"), "isolated PostgreSQL test DB not supplied")
class LegacyUpgradeTests(unittest.TestCase):
    def test_default_hybrid_backfills_and_searches_preexisting_index(self):
        asyncio.run(self.exercise(), loop_factory=asyncio.SelectorEventLoop)

    async def exercise(self):
        url = database_url(os.environ["RAG_P3_TEST_DATABASE_URL"])
        engine = create_async_engine(url, hide_parameters=True)
        model = "legacy-upgrade-" + uuid4().hex
        provider = Models(512)
        settings = SimpleNamespace(database_url=lambda: url, embedding_model=model, embedding_dimensions="512",
                                   retrieval_profile="hybrid", embeddings=lambda: provider, chat=lambda _: provider)
        expected, orphan = uuid4(), uuid4()
        vector = "[1" + ",0" * 511 + "]"
        try:
            async with engine.begin() as conn:
                await conn.execute(text("""INSERT INTO rag_chunks
                    (langchain_id, content, embedding, langchain_metadata, source_file, embedding_model)
                    VALUES (:id, :content, CAST(:vector AS vector), CAST(:metadata AS jsonb), 'SYN.docx', :model)"""), [
                    {"id": expected, "content": "核对 HTTP 413 的合成记录。", "vector": vector, "model": model,
                     "metadata": '{"case_id":"SYN","title":"SYN","section":"正文","block_start":1,"block_end":1}'},
                    {"id": orphan, "content": "HTTP 413 孤立托管块。", "vector": vector, "model": model,
                     "metadata": '{"kb_document_id":"orphan","case_id":"SYN","title":"SYN",'
                                 '"section":"正文","block_start":1,"block_end":1}'},
                ])
            app = create_app()
            with patch("app.api.Settings", return_value=settings):
                async with app.router.lifespan_context(app):
                    found = await app.state.retrieval.search("HTTP 413", await provider.aembed_query("HTTP 413"))
                    self.assertEqual(found.keyword_ids, (str(expected),))
                    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline.test") as client:
                        response = (await client.post("/ask", json={"question": "HTTP 413"})).raise_for_status().json()
                        self.assertEqual(response["checks"][0]["source_ids"], [str(expected)])
                        self.assertEqual((await client.get(f"/sources/{expected}")).status_code, 200)
                        self.assertEqual((await client.get(f"/sources/{orphan}")).status_code, 404)

                    with TemporaryDirectory() as folder:
                        path = Path(folder) / "NEW-SYN.docx"
                        write_case(path, released=False, heading="核对步骤", body="核对 HTTP 431 的合成例子。")
                        await app.state.cases.ingest(path)
                    found = await app.state.retrieval.search("HTTP 431", await provider.aembed_query("HTTP 431"))
                    self.assertEqual(found.chunks[0].metadata["case_id"], "NEW-SYN")
                    self.assertEqual(found.keyword_ids, (found.chunks[0].id,))
        finally:
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM rag_chunks WHERE embedding_model = :model"), {"model": model})
            await engine.dispose()
