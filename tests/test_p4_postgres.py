import asyncio
import json
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import create_app
from app.pilot_config import ROOT, check_embedding_dimension
from app.store import CaseStore
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import load_processing
from src.kb.postgres_sync import database_url, synchronize_postgres
from src.kb.providers.pg_hybrid import PgHybridIndex
from src.kb.retrieval import HybridRetriever, load_retrieval
from src.kb.sync import preview
from test_p3_postgres import write_case


class Models:
    def __init__(self, dimensions):
        self.dimensions = dimensions

    async def aembed_documents(self, texts):
        return [[0.0, 1.0, *([0.0] * (self.dimensions - 2))] if "ledger_id。" in body
                else [1.0, *([0.0] * (self.dimensions - 1))] for body in texts]

    async def aembed_query(self, query):
        return [1.0, *([0.0] * (self.dimensions - 1))]

    async def ainvoke(self, messages):
        hit = json.loads(messages[-1][1].split("\n")[1])["sources"][0]
        return {"status": "answered", "message": "按案例核对。", "missing_information": [],
                "checks": [{"action": hit["text"], "source_ids": [hit["id"]]}]}

    async def arerank(self, query, candidates):
        return [(index, float("ledger_id。" in candidate)) for index, candidate in enumerate(candidates)]


@unittest.skipUnless(os.environ.get("RAG_P3_TEST_DATABASE_URL"), "isolated PostgreSQL test DB not supplied")
class PostgresRetrievalTests(unittest.TestCase):
    def test_exact_recall_active_source_and_legacy_answer_contract(self):
        asyncio.run(self.exercise_database(), loop_factory=asyncio.SelectorEventLoop)

    async def exercise_database(self):
        engine = create_async_engine(database_url(os.environ["RAG_P3_TEST_DATABASE_URL"]), hide_parameters=True)
        try:
            await self.verify_retrieval(engine)
        finally:
            await engine.dispose()

    async def verify_retrieval(self, engine):
        async with engine.begin() as conn:
            if not await conn.scalar(text("SELECT to_regclass('rag_chunks') IS NOT NULL")):
                for statement in (ROOT / "db" / "init.sql").read_text().split(";"):
                    if statement.strip():
                        await conn.execute(text(statement))

        with tempfile.TemporaryDirectory() as root:
            paths = [Path(root) / name for name in ("correct", "similar")]
            for folder in paths:
                folder.mkdir()
            write_case(paths[0] / "CORRECT.docx", released=True, heading="核对步骤",
                       body="核对 HTTP 413 的试验记录，查看 ledger_id。")
            write_case(paths[1] / "SIMILAR.docx", released=True, heading="核对步骤",
                       body="核对试验记录里相近的 HTTP 4130，查看 ledger_id_archive。")
            dimensions = check_embedding_dimension()
            model = "p4-" + uuid4().hex
            models = Models(dimensions)
            connector, processing = LocalFolder(), load_processing()
            sources = [SourcePolicy(id="synth-" + uuid4().hex, path=str(folder), system=system,
                                    type="local_folder", permission_mode="all_visible", confirmed_by="local",
                                    doc_type="case", project_search_key=system) for folder, system in zip(
                                        paths, ("north", "south"), strict=True)]
            for source in sources:
                report = preview(connector, source, processing)
                self.assertEqual(report["counts"]["eligible"], 1)
                await synchronize_postgres(engine, connector, source, processing, report["approval_id"],
                                           embeddings=models, model=model, dimensions=dimensions)

            index, config = PgHybridIndex(engine), load_retrieval()
            query = "HTTP 413 ledger_id"
            vector = await models.aembed_query(query)
            only_vector = await HybridRetriever(index, config, "vector", model).search(query, vector)
            self.assertEqual([row.metadata["case_id"] for row in only_vector.chunks], ["SIMILAR", "CORRECT"])
            retriever = HybridRetriever(index, config, "hybrid", model)
            hybrid = await retriever.search(query, vector)
            self.assertEqual([row.metadata["case_id"] for row in hybrid.chunks], ["CORRECT", "SIMILAR"])
            correct, similar = (UUID(hit.id) for hit in hybrid.chunks)
            self.assertEqual(hybrid.keyword_ids, (str(correct),))
            for probe in ("HTTP 413", "ledger_id"):
                precise = await retriever.search(probe, vector)
                self.assertEqual(precise.chunks[0].id, str(correct))
                self.assertEqual(precise.keyword_ids, (str(correct),))
            self.assertEqual(hybrid.parents[str(correct)], hybrid.chunks[0].page_content)
            with_rerank = await HybridRetriever(index, config, "rerank", model, models).search(query, vector)
            self.assertEqual(with_rerank.rerank_scores, {str(correct): 1.0, str(similar): 0.0})
            filtered = HybridRetriever(index, config, "filtered", model, models)
            matched = await filtered.search("系统：north\n" + query, vector)
            self.assertEqual([hit.id for hit in matched.chunks], [str(correct)])
            unknown = await filtered.search("系统：unknown\n" + query, vector)
            self.assertEqual(unknown.relaxed_filters, ("system",))
            strict = HybridRetriever(index, config.model_copy(update={"strict_project": True}), "filtered", model)
            self.assertEqual((await strict.search("系统：north\n项目：unknown\n" + query, vector)).chunks, [])

            @asynccontextmanager
            async def services(application):
                settings = SimpleNamespace(embedding_model=model, embedding_dimensions=str(dimensions),
                                           embeddings=lambda: models)
                application.state.cases = CaseStore(engine, settings)
                application.state.retrieval = filtered
                application.state.chat = models
                yield

            app = create_app(services)
            async with app.router.lifespan_context(app):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline.test") as client:
                    answer = (await client.post("/ask", json={"question": query})).json()
                    self.assertEqual(answer["checks"][0]["source_ids"], [str(correct)])
                    self.assertEqual((await client.get(f"/sources/{correct}")).status_code, 200)
                    relaxed = await client.post("/ask", json={"question": "系统：unknown\n" + query})
                    self.assertEqual(relaxed.json()["status"], "clarify")
                    async with engine.begin() as conn:
                        await conn.execute(text("UPDATE kb_p3_sources SET enabled=false WHERE source_id=:id"),
                                           {"id": sources[0].id})
                    self.assertEqual((await client.get(f"/sources/{correct}")).status_code, 404)
                    replacement = await client.post("/retrieve", json={"question": query})
                    self.assertEqual([hit["chunk_id"] for hit in replacement.json()], [str(similar)])
