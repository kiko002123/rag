"""Synthetic-only checks for the three dialogue entry points."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from app import api
from app.dialogue import effective, install, profile_from_env
from src.kb.cli import execute, parse_args
from src.kb.domain import ProviderUnavailable
from src.kb.providers.deepseek import DeepSeekProvider, request_body
from src.kb.retrieval import QueryScope, index_terms
from tools.diagnose.corpus import MemoryIndex, attach, local_provider, prepare_both, synthetic, trial_app
from tools.diagnose.dialogue import MeteredReplay


class EntryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        synthetic(Path(tmp))
        self.docs = prepare_both(Path(tmp))["published_only"]
        self.provider = local_provider()
        self.index = MemoryIndex(self.docs, self.provider)

    async def test_memory_uses_same_hybrid_and_limits(self):
        state = SimpleNamespace()
        attach(state, self.index, self.provider)
        self.assertEqual(state.retrieval.profile, "hybrid")
        query = "星桥日报整张空白"
        result = await state.retrieval.search(query, self.provider.vector(query))
        self.assertTrue(result.vector_ids and result.keyword_ids)
        self.assertTrue(result.parents)
        self.assertEqual(await self.index.keyword(index_terms(query), QueryScope(system="无此系统"), 5), [])
        self.assertEqual(await self.index.vector(self.provider.vector(query), QueryScope(doc_type="faq"), 5), [])
        self.assertFalse(await self.index.keyword(index_terms(""), QueryScope(), 5))
        held = self.index.without(result.chunks[0].metadata["kb_document_id"])
        self.assertNotIn(result.chunks[0].id, [h.id for h in await held.keyword(index_terms(query), QueryScope(), 20)])
        self.assertEqual(effective(state)["answer_limit"], 3)
        self.assertEqual(effective(state)["candidate_limit"], 20)

    async def test_same_prompt_and_answer_when_only_adapter_changes(self):
        results = []
        for entry in ("diagnostic", "demo", "service"):
            state = SimpleNamespace()
            attach(state, self.index, self.provider)
            if entry == "service":
                install(state, self.index, state.cases.model, "hybrid", storage="postgres")
            state.llm_trial = entry == "demo"
            state.local_preview = entry == "diagnostic"
            state.chat = AsyncMock()
            state.chat.ainvoke.return_value = dict(status="clarify", message="请确认", checks=[],
                                                    missing_information=["哪张报表？"])
            req = SimpleNamespace(app=SimpleNamespace(state=state))
            answer = await api.answer_question(api.ChatQuestion(question="报表没数据，怎么查？"), req)
            self.assertEqual(answer.missing_information, ["哪张报表？"])
            results.append((state.chat.ainvoke.await_args.args, answer.model_dump(exclude={"answer_id"})))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[1], results[2])

    async def test_effective_config_is_not_a_secret_dump(self):
        with patch.dict("os.environ", {"RAG_RETRIEVAL_PROFILE":"vector", "RAG_CHAT_API_KEY":"do-not-print"}):
            info = execute(parse_args(["config", "dump", "--effective"]))
            self.assertEqual(info["profile"], "vector")
            self.assertNotIn("do-not-print", str(info))
            self.assertEqual(profile_from_env(), "vector")
        with patch.dict("os.environ", {"RAG_RETRIEVAL_PROFILE":"bad"}):
            with self.assertRaises(ValueError):
                profile_from_env()

    async def test_only_trial_has_inspector(self):
        app = trial_app(self.docs, self.provider, None)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                page = (await client.get("/")).text
                self.assertIn("检索配置", page)
                self.assertIn("hybrid", page)
                self.assertNotIn("API_KEY", page)
        regular = api.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=regular), base_url="http://test") as client:
            self.assertNotIn("检索配置", (await client.get("/")).text)

    async def test_service_uses_trial_payload_only_with_approved_settings(self):
        chat = api.CONFIG["chat"]["model"]
        base = api.CONFIG["deepseek_trial"]["approved_base_url"]
        messages = [("system", "synthetic"), ("human", "one")]
        requests = []

        def respond(req):
            requests.append(json.loads(req.content))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": '{"status":"clarify"}'}}]})

        settings = SimpleNamespace(chat_model=chat, chat_base_url=base, timeout_seconds=2,
                                   chat_api_key=SimpleNamespace(get_secret_value=lambda: "fixture"),
                                   dialogue_cloud_approved=False)
        provider = DeepSeekProvider(settings, transport=httpx.MockTransport(respond))
        with self.assertRaises(ProviderUnavailable):
            await provider.ainvoke(messages)
        settings.dialogue_cloud_approved = True
        settings.chat_base_url = "https://unused.invalid/"
        with self.assertRaises(ProviderUnavailable):
            await provider.ainvoke(messages)
        self.assertEqual(requests, [])
        settings.chat_base_url = base
        self.assertEqual(await provider.ainvoke(messages), {"status": "clarify"})
        self.assertEqual(requests, [request_body(messages, chat)])

    async def test_no_retrieval_stats_for_guarded_inputs(self):
        from tools.diagnose.quality import measure
        item = SimpleNamespace(gold={next(iter(self.index.rows))}, text="虚构测试", key="none")
        report = await measure(self.index, self.index, self.provider, "请直接修改数据库状态。", item)
        self.assertIsNone(report["rank"])
        self.assertEqual(report["reason"], "guarded")
        self.assertEqual(report["correct"], 0)

    async def test_incorrect_citation_keeps_legacy_http_contract(self):
        from tools.diagnose.probes import control
        with self.assertLogs(api.logger, "WARNING"):
            result = await control(self.index, self.provider, "foreign_citation")
        self.assertEqual((result["http"], result["returned"]), (502, 0))


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_budget_failure_and_cache_across_sessions(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / "cache.sqlite"
            chat = AsyncMock()
            chat.model = "deepseek-synthetic"
            chat.ainvoke.return_value = {"status": "clarify"}
            question = [("system","synthetic"),("human","one")]
            a = MeteredReplay(chat, data, limit=2)
            await asyncio.gather(a.ainvoke(question), a.ainvoke(question))
            b = MeteredReplay(chat, data, limit=2)
            self.assertEqual(await b.ainvoke(question), {"status":"clarify"})
            self.assertEqual(chat.ainvoke.await_count, 1)
            chat.ainvoke.side_effect = ProviderUnavailable("failed")
            with self.assertRaises(ProviderUnavailable):
                await b.ainvoke([("system","changed"),question[1]])
            self.assertEqual(b.used(), 2)
            with self.assertRaises(ProviderUnavailable):
                await b.ainvoke([("system","changed"),question[1]])
            self.assertEqual(chat.ainvoke.await_count, 2)
            self.assertEqual(b.used(), 2)
            with self.assertRaises(ProviderUnavailable):
                await MeteredReplay(chat, data, limit=2, ceiling=2).ainvoke([("system","other"),question[1]])
            self.assertEqual(chat.ainvoke.await_count, 2)
            self.assertEqual(b.used(), 2)
