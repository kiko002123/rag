import asyncio
import json
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from docx import Document
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import create_app
from app.pilot_config import ROOT, check_embedding_dimension
from app.store import CaseStore
from src.kb.connectors import ConnectorError
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import load_processing
from src.kb.postgres_sync import database_url, synchronize_postgres
from src.kb.providers.replay import Recording, RecordingProvider, ReplayProvider
from src.kb.sync import preview


class Models:
    def __init__(self, dimensions):
        self.vector = [1.0] + [0.0] * (dimensions - 1)

    async def aembed_documents(self, texts):
        return [self.vector for item in texts]

    async def aembed_query(self, query):
        return self.vector

    async def ainvoke(self, messages):
        evidence = json.loads(messages[-1][1].split("\n")[1])["sources"]
        assert "核对试验箱读数" in evidence[0]["text"]
        return {"status": "answered", "message": "先核对已发布的试验箱案例。", "checks": [
            {"action": "核对试验箱读数。", "source_ids": [evidence[0]["id"]]}], "missing_information": []}


def write_case(path, *, released, heading, body):
    doc = Document()
    doc.add_paragraph(path.stem, style="Title")
    if released:
        doc.add_heading("文档属性", level=1)
        table = doc.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "发布状态"
        table.cell(0, 1).text = "已发布"
    doc.add_heading(heading, level=1)
    doc.add_paragraph(body)
    doc.save(path)


class TestDatabaseGuard(unittest.TestCase):
    def test_legacy_and_non_postgres_databases_are_rejected(self):
        for url in ("postgresql+psycopg://localhost/rag", "sqlite:///rag_p3_test_x"):
            with self.subTest(url=url), self.assertRaisesRegex(ConnectorError, "isolated_postgres"):
                database_url(url)
        self.assertEqual(database_url("postgresql+psycopg://localhost/rag_p3_test_local").database,
                         "rag_p3_test_local")


@unittest.skipUnless(os.environ.get("RAG_P3_TEST_DATABASE_URL"), "isolated PostgreSQL test DB not supplied")
class TestPostgresPipeline(unittest.TestCase):
    def test_sync_ask_source_and_withdrawal(self):
        asyncio.run(self.exercise_database(), loop_factory=asyncio.SelectorEventLoop)

    async def exercise_database(self):
        engine = create_async_engine(database_url(os.environ["RAG_P3_TEST_DATABASE_URL"]), hide_parameters=True)
        try:
            await self.verify_pipeline(engine)
        finally:
            await engine.dispose()

    async def verify_pipeline(self, engine):
        async with engine.begin() as conn:
            if not await conn.scalar(text("SELECT to_regclass('rag_chunks') IS NOT NULL")):
                for statement in (ROOT / "db" / "init.sql").read_text().split(";"):
                    if statement.strip():
                        await conn.execute(text(statement))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            published = root / "SYN-P3.docx"
            write_case(published, released=True, heading="核对步骤", body="核对试验箱读数。")
            write_case(root / "UNKNOWN.docx", released=False, heading="未发布记录", body="观察观测柱指示灯。")
            write_case(root / "RISK.docx", released=True, heading="处理步骤", body="执行冲正并补录。")
            source = SourcePolicy(id="synth-" + uuid4().hex, type="local_folder", path=str(root),
                                  permission_mode="all_visible", confirmed_by="synthetic operator", doc_type="case")
            connector = LocalFolder()
            rules = load_processing()
            report = preview(connector, source, rules)
            self.assertEqual(report["counts"]["eligible"], 1)
            self.assertEqual({issue for doc in report["documents"] for issue in doc["issues"]},
                             {"release_gate", "high_risk_action"})
            self.assertEqual(report["review_queue"]["items"][0]["kind"], "action_risk")

            dims = check_embedding_dimension()
            model = "synthetic-p3-" + uuid4().hex
            fixture = Models(dims)
            recording = Recording()
            provider = RecordingProvider(recording, generation=fixture, embedding=fixture)

            async def sync(engine, models, approval=None):
                return await synchronize_postgres(engine, connector, source, rules, approval,
                                                  embeddings=models, model=model, dimensions=dims)

            with self.assertRaisesRegex(ConnectorError, "source_approval_required"):
                await sync(engine, provider)
            stored = await sync(engine, provider, report["approval_id"])
            self.assertEqual(stored["sync"], {"updated": 1, "unchanged": 0, "withdrawn": 0, "active_blocks": 1})
            self.assertEqual((await sync(engine, ReplayProvider(Recording())))['sync']['unchanged'], 1)

            @asynccontextmanager
            async def services(app):
                settings = SimpleNamespace(embedding_model=model, embedding_dimensions=str(dims),
                                           embeddings=lambda: provider)
                app.state.cases = CaseStore(engine, settings)
                app.state.vectors = await app.state.cases.vector_store()
                app.state.chat = provider
                yield

            application = create_app(services)
            query = {"question": "试验箱异常怎么核对？"}
            async with application.router.lifespan_context(application):
                async with AsyncClient(transport=ASGITransport(app=application), base_url="http://offline.test") as client:
                    self.assertEqual((await client.get("/")).status_code, 200)
                    result = await client.post("/ask", json=query)
                    self.assertEqual(result.status_code, 200, result.text)
                    answer = result.json()
                    self.assertEqual(answer["status"], "answered")
                    chunk_id, = answer["checks"][0]["source_ids"]
                    endpoint = f"/sources/{chunk_id}"
                    self.assertEqual((await client.get(endpoint)).json()["section"], "核对步骤")
                    self.assertEqual((await client.post("/retrieve", json=query)).json()[0]["chunk_id"], chunk_id)

                    published.unlink()
                    withdrawn = await sync(engine, ReplayProvider(recording))
                    self.assertEqual((withdrawn["sync"]["withdrawn"], withdrawn["sync"]["active_blocks"]), (1, 0))
                    self.assertEqual((await client.post("/retrieve", json=query)).json(), [])
                    self.assertEqual((await client.get(endpoint)).status_code, 404)

            async with engine.connect() as conn:
                row = (await conn.execute(text("SELECT status, blocks, chunk_ids, withdrawn_at IS NOT NULL AS dated "
                                               "FROM kb_p3_revisions WHERE source_id=:id"),
                                          {"id": source.id})).one()
                self.assertEqual(tuple(row), ("withdrawn", None, [chunk_id], True))
