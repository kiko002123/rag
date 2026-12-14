import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

from httpx import Request
from openai import APIConnectionError

from app import api
from app.pilot_config import CONFIG
from app.settings import Settings
from src.kb.domain import ProviderUnavailable, RankedChunk
from src.kb.providers import pgvector


class ProviderAdapterTests(unittest.IsolatedAsyncioTestCase):
    def settings(self):
        return Settings(
            postgres_password="synthetic",
            chat_base_url="http://synthetic.invalid/chat",
            chat_api_key="synthetic",
            chat_model=CONFIG["chat"]["legacy_bailian_model"],
            embedding_base_url="http://synthetic.invalid/embedding",
            embedding_api_key="synthetic",
            embedding_model=CONFIG["embedding"]["model"],
            embedding_dimensions=str(CONFIG["embedding"]["dim"]),
            timeout_seconds=CONFIG["provider"]["timeout_seconds"],
        )

    async def test_bailian_preserves_model_parameters_and_structured_output(self):
        settings = self.settings()
        messages = [("system", "Synthetic prompt"), ("human", "Synthetic question")]
        result = api.Answer(
            status="answered", message="Synthetic answer",
            checks=[api.Check(action="Inspect", source_ids=[UUID(int=1)])], missing_information=[],
        )
        with patch("src.kb.providers.bailian.OpenAIEmbeddings") as embedding_constructor, \
             patch("src.kb.providers.bailian.ChatOpenAI") as chat_constructor:
            embedding = embedding_constructor.return_value
            embedding.aembed_query = AsyncMock(return_value=[1.0])
            embedding.aembed_documents = AsyncMock(return_value=[[1.0]])
            chat = chat_constructor.return_value
            runnable = chat.with_structured_output.return_value
            runnable.ainvoke = AsyncMock(return_value=result)

            embeddings = settings.embeddings()
            generation = settings.chat(api.Answer)
            self.assertEqual(await embeddings.aembed_query("query"), [1.0])
            self.assertEqual(await embeddings.aembed_documents(["source"]), [[1.0]])
            generated = await generation.ainvoke(messages)
            self.assertEqual(api.Answer.model_validate(generated), result)

            embedding_constructor.assert_called_once_with(
                model=settings.embedding_model, base_url=str(settings.embedding_base_url),
                api_key=settings.embedding_api_key, dimensions=CONFIG["embedding"]["dim"],
                chunk_size=CONFIG["embedding"]["batch_size"],
                check_embedding_ctx_length=CONFIG["embedding"]["check_context_length"],
                model_kwargs={"encoding_format": CONFIG["embedding"]["encoding_format"]},
                request_timeout=settings.timeout_seconds, max_retries=CONFIG["embedding"]["max_retries"],
            )
            chat_constructor.assert_called_once_with(
                model=settings.chat_model, base_url=str(settings.chat_base_url),
                api_key=settings.chat_api_key, use_responses_api=CONFIG["chat"]["use_responses_api"],
                temperature=CONFIG["chat"]["temperature"], max_tokens=CONFIG["chat"]["max_tokens"],
                timeout=settings.timeout_seconds, max_retries=CONFIG["chat"]["max_retries"],
                extra_body={"enable_thinking": CONFIG["chat"]["enable_thinking"]},
            )
            chat.with_structured_output.assert_called_once_with(api.Answer, method="json_schema", strict=True)
            runnable.ainvoke.assert_awaited_once_with(messages)

            failure = APIConnectionError(request=Request("POST", "http://synthetic.invalid"))
            embedding.aembed_query.side_effect = failure
            embedding.aembed_documents.side_effect = failure
            runnable.ainvoke.side_effect = failure
            for call, data in (
                (embeddings.aembed_query, "query"), (embeddings.aembed_documents, ["source"]),
                (generation.ainvoke, messages),
            ):
                with self.assertRaises(ProviderUnavailable) as caught:
                    await call(data)
                self.assertIs(caught.exception.__cause__, failure)

    async def test_pgvector_keeps_lookup_arguments_order_and_metadata(self):
        engine, wrapped_engine, embeddings = Mock(), Mock(), Mock()
        docs = [
            (SimpleNamespace(id="first", page_content="First synthetic section",
                             metadata={"source_file": "one.docx", "embedding_model": "fixture"}), .10),
            (SimpleNamespace(id="second", page_content="Second synthetic section",
                             metadata={"source_file": "two.docx", "embedding_model": "fixture"}), .10),
        ]
        store = SimpleNamespace(asimilarity_search_with_score_by_vector=AsyncMock(return_value=docs))
        vector = [1.0, 0.0]
        with patch.object(pgvector.PGEngine, "from_engine", return_value=wrapped_engine) as bind, \
             patch.object(pgvector.PGVectorStore, "create", new_callable=AsyncMock, return_value=store) as create:
            index = await pgvector.PgVectorIndex.create(engine, embeddings)
            results = await index.search_by_vector(vector, limit=3, embedding_model="fixture")
        bind.assert_called_once_with(engine)
        create.assert_awaited_once_with(
            engine=wrapped_engine, table_name="rag_chunks", embedding_service=embeddings,
            metadata_columns=["source_file", "embedding_model"],
        )
        store.asimilarity_search_with_score_by_vector.assert_awaited_once_with(
            vector, k=3, filter={"embedding_model": "fixture"},
        )
        self.assertEqual(results, [RankedChunk(doc.id, doc.page_content, doc.metadata, distance)
                                   for doc, distance in docs])

    async def test_vector_lifespan_wires_adapters_and_disposes_engine(self):
        settings = Mock()
        settings.retrieval_profile = "vector"
        generation = Mock()
        settings.chat.return_value = generation
        engine = SimpleNamespace(dispose=AsyncMock())
        index = Mock()
        cases = SimpleNamespace(vector_store=AsyncMock(return_value=index), initialize_feedback=AsyncMock())
        application = api.create_app()
        with patch.object(api, "Settings", return_value=settings), \
             patch.object(api, "create_async_engine", return_value=engine) as create_engine, \
             patch.object(api, "CaseStore", return_value=cases) as case_store:
            async with application.router.lifespan_context(application):
                self.assertIs(application.state.cases, cases)
                self.assertIs(application.state.vectors, index)
                self.assertIs(application.state.chat, generation)
        create_engine.assert_called_once_with(settings.database_url.return_value, hide_parameters=True)
        case_store.assert_called_once_with(engine, settings)
        settings.chat.assert_called_once_with(api.Answer)
        cases.vector_store.assert_awaited_once()
        cases.initialize_feedback.assert_awaited_once()
        engine.dispose.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
