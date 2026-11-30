import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from httpx import ASGITransport, AsyncClient

from app.api import create_app
from app.pilot_config import CONFIG, check_embedding_dimension
from app.store import CaseStore
from app.word import parse_word
from scripts.smoke import EMPTY, PARTIAL, SUPPORTED_SECTION, make_fixture
from src.kb.domain import RankedChunk
from src.kb.providers.replay import Recording, RecordingProvider, ReplayMiss, ReplayProvider


class SyntheticModels:
    async def aembed_documents(self, texts):
        return [self.vector() for _ in texts]

    async def aembed_query(self, text):
        return self.vector()

    async def ainvoke(self, messages):
        user_message = messages[-1][1]
        if PARTIAL in user_message:
            return {
                "status": "answered",
                "message": "核对同一楼栋和月份",
                "checks": [{"action": "核对抄表和应收记录", "source_ids": [str(UUID(int=1))]}],
                "missing_information": [],
            }
        return {
            "status": "insufficient_evidence",
            "message": "现有案例仅覆盖部分缺数",
            "checks": [],
            "missing_information": ["报表取数规则或生成任务记录"],
        }

    async def arerank(self, query, candidates):
        return [(index, 1.0 / (index + 1)) for index in range(len(candidates))]

    @staticmethod
    def vector():
        return [1.0, *([0.0] * (check_embedding_dimension() - 1))]


class SyntheticIndex:
    model = CONFIG["embedding"]["model"]
    dimensions = check_embedding_dimension()
    validate_vectors = CaseStore.validate_vectors

    def __init__(self, provider, docs):
        self.embeddings = provider
        self.hits = [
            RankedChunk(
                id=str(UUID(int=index)),
                page_content=doc.page_content,
                metadata={**doc.metadata, "source_file": "SYN-001.docx", "embedding_model": self.model},
                distance=index / 10,
            )
            for index, doc in enumerate(docs, start=1)
        ]

    async def search_by_vector(self, vector, *, limit, embedding_model):
        if vector != SyntheticModels.vector() or embedding_model != self.model:
            raise AssertionError("Unexpected vector search input")
        return self.hits[:limit]

    async def source(self, chunk_id):
        hit = next((item for item in self.hits if item.id == str(chunk_id)), None)
        if hit is None:
            return None
        metadata = dict(hit.metadata)
        source_file = metadata.pop("source_file")
        return {"source_file": source_file, "content": hit.page_content, "langchain_metadata": metadata}


class ProviderReplayTests(unittest.IsolatedAsyncioTestCase):
    async def exercise_pilot(self, provider, docs):
        vectors = await provider.aembed_documents([doc.page_content for doc in docs])
        index = SyntheticIndex(provider, docs)
        index.validate_vectors(vectors, len(docs))

        @asynccontextmanager
        async def offline_services(application):
            application.state.cases = index
            application.state.vectors = index
            application.state.chat = provider
            yield

        application = create_app(offline_services)
        async with application.router.lifespan_context(application):
            async with AsyncClient(transport=ASGITransport(app=application), base_url="http://test.invalid") as client:
                health = await client.get("/health")
                found = await client.post("/retrieve", json={"question": PARTIAL})
                direct = await client.post("/ask", json={"question": PARTIAL})
                insufficient = await client.post("/ask", json={"question": EMPTY})
                source = await client.get(f"/sources/{UUID(int=1)}")

        self.assertEqual([r.status_code for r in (health, found, direct, insufficient, source)], [200] * 5)
        self.assertEqual(health.json(), {"status": "ok"})
        self.assertEqual(len(found.json()), 3)
        self.assertEqual(found.json()[0]["section"], SUPPORTED_SECTION)
        self.assertEqual(direct.json()["status"], "answered")
        self.assertEqual(insufficient.json()["status"], "insufficient_evidence")
        self.assertEqual(direct.json()["checks"][0]["source_ids"], [source.json()["chunk_id"]])
        self.assertEqual((source.json()["block_start"], source.json()["block_end"]), (5, 7))
        answers = [response.json() for response in (direct, insufficient)]
        for answer in answers:
            UUID(answer.pop("answer_id"))
        return found.json(), answers, source.json()

    async def test_record_and_replay_the_legacy_endpoints_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture, recording_path = (Path(directory) / name for name in ("SYN-001.docx", "synthetic.json"))
            make_fixture(fixture)
            docs = sorted(parse_word(fixture), key=lambda item: item.metadata["section"] != SUPPORTED_SECTION)
            self.assertEqual(len(docs), 5)
            models = SyntheticModels()
            recording = Recording()
            recorder = RecordingProvider(recording, embedding=models, generation=models, rerank=models)
            with patch("socket.create_connection", side_effect=AssertionError("network access")), \
                 patch("socket.getaddrinfo", side_effect=AssertionError("DNS access")), \
                 patch("src.kb.providers.bailian.OpenAIEmbeddings", side_effect=AssertionError("live embeddings")), \
                 patch("src.kb.providers.bailian.ChatOpenAI", side_effect=AssertionError("live generation")):
                reference = await self.exercise_pilot(recorder, docs)
                expected_ranking = await recorder.arerank("Synthetic ranking", ["alpha", "beta"])
                recording.save(recording_path)
                self.assertNotIn(PARTIAL, recording_path.read_text(encoding="utf-8"))
                self.assertEqual(json.loads(recording_path.read_bytes())["version"], 1)
                replay = ReplayProvider(Recording.load(recording_path))
                self.assertEqual(await self.exercise_pilot(replay, docs), reference)
                self.assertEqual(await self.exercise_pilot(replay, docs), reference)
                self.assertEqual(await replay.arerank("Synthetic ranking", ["alpha", "beta"]), expected_ranking)
                with self.assertRaises(ReplayMiss):
                    await replay.aembed_query("This query is absent from the recording")

    async def test_a_recorded_vector_cannot_be_overwritten_by_a_different_result(self):
        recording = Recording()
        models = SyntheticModels()
        recorder = RecordingProvider(recording, embedding=models, generation=models)
        self.assertEqual(await recorder.aembed_query("repeat"), models.vector())
        with patch.object(models, "aembed_query", return_value=[2.0]):
            with self.assertRaisesRegex(ValueError, "conflicting"):
                await recorder.aembed_query("repeat")
        self.assertEqual(await ReplayProvider(recording).aembed_query("repeat"), models.vector())


if __name__ == "__main__":
    unittest.main()
