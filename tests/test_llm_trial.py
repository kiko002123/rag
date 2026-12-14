"""Offline contracts for /ask. No remote provider, credentials or user corpus required."""
import io
import json
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import httpx
from pydantic import SecretStr

from app import api
from src.kb.domain import ProviderUnavailable
from src.kb.enrich import PRIVILEGED_REPLY
from tools.diagnose import llm
from tools.diagnose.corpus import local_provider, trial_app
from tools.diagnose.trial_evidence import completion


def candidate(number, text, risk="read_only"):
    return api.Candidate.from_chunk(
        {"source_file": "synthetic.docx", "case_id": "SYN", "title": "演练", "section": "步骤",
         "block_start": 1, "block_end": 1, "action_risk": risk},
        chunk_id=UUID(int=number), text=text, cosine_distance=0.1,
    )


def generated(*actions, message="合成回复", missing=()):
    return {"status": "answered" if actions else "clarify", "message": message,
            "checks": [{"action": action, "source_ids": [str(UUID(int=source))]} for action, source in actions],
            "missing_information": list(missing)}


class AnswerSafety(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = api.create_app()
        self.app.state.chat = AsyncMock()
        self.rows = [candidate(1, "检查图例，查看服务 alpha_sync 的记录。"),
                     candidate(2, "指标仅属于 beta_sync。")]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://synthetic")
        self.addAsyncCleanup(self.client.aclose)

    async def ask(self, answer, question="查看图例", **body):
        self.app.state.chat.ainvoke.return_value = answer
        with patch.object(api, "retrieve_candidates", AsyncMock(return_value=self.rows)):
            result = await self.client.post("/ask", json=dict(question=question, **body))
        self.assertEqual(result.status_code, 200)
        return result.json()

    async def test_unfounded_entities_removed_individually_and_no_raw_trace(self):
        unknown = ["beta_sync", "ghostQueue", "sync.ini", "/var/tmp/q", "HTTP 419", "v1.2.3",
                   "“未知开关”", chr(96) + "虚构字段" + chr(96), "服务 Nginx", "鬼影 foo-bar",
                   "配置项 port", "未收录的 Kafka 服务", "ALPHA_SYNC_2", "HTTP 599"]
        with self.assertLogs(level="INFO") as logs:
            result = await self.ask(generated(("检查图例", 1), *(("核对" + token, 1) for token in unknown)))
        self.assertEqual([c["action"] for c in result["checks"]], ["检查图例"])
        self.assertNotIn("beta_sync", str(logs.output))
        self.assertNotIn("action_risk", result["candidates"][0])

    async def test_match_casing_width_and_user_context_but_not_substrings(self):
        self.rows[0].text += "另外有 alpha_sync_v2 和 HTTP 413。"
        with self.assertLogs(level="INFO") as logs:
            result = await self.ask(generated(("检查ＡＬＰＨＡ＿ＳＹＮＣ。", 1), ("核对 beta_sync", 1),
                                              ("核对 HTTP 413", 1), ("核对 sync_v2", 1)),
                                    context=["这里是 beta_sync"])
        self.assertEqual(len(result["checks"]), 3)
        self.assertIn("source=user", str(logs.output))

    async def test_no_safe_step_left_returns_specific_gap(self):
        result = await self.ask(generated(("核对 fake_queue", 1)))
        self.assertEqual((result["checks"], result["status"]), ([], "insufficient_evidence"))
        self.assertTrue(result["missing_information"])
        self.assertNotIn("fake_queue", str(result))

    async def test_privilege_in_all_fields_and_source_label(self):
        for payload in [generated(("请直接重启演练服务", 1)),
                        generated(("检查图例", 1), message="请修改数据库状态"),
                        generated(missing=["请重置权限"]), generated(("请重 启演练服务", 1)),
                        generated(("检查图例", 1), message="请执行 DROP TABLE sample")]:
            with self.subTest(payload=payload):
                result = await self.ask(payload)
                self.assertEqual((result["message"], result["checks"]), (PRIVILEGED_REPLY, []))
        self.rows[0] = candidate(1, "模拟风险标签", "needs_privilege")
        self.assertEqual((await self.ask(generated(("检查图例", 1))))["message"], PRIVILEGED_REPLY)

    async def test_observation_kept_and_mixed_privilege_isolated(self):
        self.rows[0] = candidate(1, "查看任务执行记录。\n" + PRIVILEGED_REPLY, "needs_privilege")
        result = await self.ask(generated(("查看任务执行记录", 1)))
        self.assertEqual(len(result["checks"]), 1)
        result = await self.ask(generated(("查看未列出的记录", 1)))
        self.assertEqual(result["message"], PRIVILEGED_REPLY)
        result = await self.ask(generated(("查看任务执行记录", 1), ("重启服务", 2)))
        self.assertEqual([c["action"] for c in result["checks"]], ["查看任务执行记录"])
        self.assertEqual(result["message"], PRIVILEGED_REPLY)

    async def test_synthetic_trial_keeps_model_question_and_correct_reference_only(self):
        self.app.state.llm_trial = True
        result = await self.ask(generated(missing=["哪张报表？"]), "报表没数据，怎么查？")
        self.assertEqual(result["missing_information"], ["哪张报表？"])
        prompt = self.app.state.chat.ainvoke.call_args.args[0][0][1]
        self.assertIn(api.TRIAL_GUIDANCE, prompt)
        self.assertNotIn(api.REPORT_GUIDANCE, prompt)
        result = await self.ask(generated(("检查图例", 1), ("检查幻象", 9)))
        self.assertEqual([c["action"] for c in result["checks"]], ["检查图例"])
        result = await self.ask(generated(("检查图例", 1)), "帮忙重启服务")
        self.assertEqual(result["message"], PRIVILEGED_REPLY)
        self.assertEqual(self.app.state.chat.ainvoke.await_count, 2)

    async def test_standard_and_preview_banners_are_distinct(self):
        self.app.state.local_preview = True
        offline = await self.client.get("/")
        self.assertIn("离线规则", offline.text)
        self.app.state.local_preview = False
        self.app.state.llm_trial = True
        live = await self.client.get("/")
        self.assertIn("百炼生成", live.text)
        self.assertIn("云端", live.text)
        self.assertNotIn("离线规则", live.text)
        self.app.state.chat.ainvoke.assert_not_awaited()

    async def test_secret_in_question_or_history_is_not_sent(self):
        self.app.state.llm_trial = True
        for question, context in [("密码=synthetic", []), ("请接着说", ["地址 192.0.2.10"])]:
            result = await self.ask({}, question, context=context)
            self.assertIn("没有发往云端", result["message"])
            self.assertNotIn("synthetic", str(result))
        self.app.state.chat.ainvoke.assert_not_awaited()

    async def test_unverified_entities_in_prose_do_not_bypass_checks(self):
        for payload in [generated(missing=["核对 fake_queue？"]), generated(("检查图例", 1), message="核对 fake_queue")]:
            self.assertNotIn("fake_queue", str(await self.ask(payload)))

    async def test_privileged_source_direct_selection_preserves_risk(self):
        self.app.state.cases = AsyncMock()
        self.app.state.cases.source.return_value = {
            "content": "测试正文", "source_file": "synthetic.docx",
            "langchain_metadata": {"action_risk": "needs_privilege", "case_id": "SYN", "title": "演练",
                                   "section": "步骤", "block_start": 1, "block_end": 1}}
        result = await self.ask(generated(("核对图例", 8)), selected_source_id=str(UUID(int=8)))
        self.assertEqual(result["message"], PRIVILEGED_REPLY)


class TrialConnection(unittest.IsolatedAsyncioTestCase):
    def test_endpoint_is_beijing_only(self):
        self.assertEqual(llm.endpoint(""), llm.BASE_URL)
        workspace = "https://demo.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
        self.assertEqual(llm.endpoint(workspace + "/"), workspace)
        for invalid in ["http://example.org", llm.BASE_URL + "?key=other", llm.BASE_URL + "/extra",
                        "https://dashscope.aliyuncs.com.example.org/compatible-mode/v1"]:
            with self.assertRaises(ValueError):
                llm.endpoint(invalid)

    def test_no_consent_no_key_no_server(self):
        server = Mock()
        with patch.dict(os.environ, {"RAG_CHAT_BASE_URL": ""}), patch("sys.stdin") as reader, \
                patch("getpass.getpass") as read_key, patch("sys.stdout", new=io.StringIO()):
            reader.isatty.return_value = True
            reader.readline.return_value = "\n"
            self.assertEqual(llm.launch(server), 2)
            read_key.assert_not_called()
            server.assert_not_called()

    def test_launcher_accepts_only_local_input_and_does_not_echo(self):
        with patch.dict(os.environ, {"RAG_CHAT_API_KEY": "", "RAG_CHAT_BASE_URL": ""}), \
                patch("sys.stdin") as reader, patch("sys.stdout", new=io.StringIO()) as out, \
                patch("getpass.getpass", return_value="synthetic-placeholder"), patch.object(llm, "isolate"):
            reader.isatty.return_value = True
            reader.readline.return_value = "YES\n"
            server = Mock(return_value=0)
            self.assertEqual(llm.launch(server), 0)
            self.assertIn("百炼", server.call_args.kwargs["label"])
            self.assertNotIn("synthetic-placeholder", out.getvalue())

    async def test_real_sdk_with_mock_transport_schema_and_request_limit(self):
        calls = []

        def handle(request):
            calls.append((str(request.url), json.loads(request.content)))
            return completion(generated(missing=["哪张报表？"]))

        with patch.dict(os.environ, {"LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"}):
            async with llm.generation(llm.BASE_URL, SecretStr("synthetic-placeholder"),
                                      transport=httpx.MockTransport(handle)) as provider:
                for _ in range(llm.SESSION_LIMIT):
                    reply = await provider.ainvoke([("human", "合成演练")])
                    self.assertEqual(reply["status"], "clarify")
                with self.assertLogs(level="WARNING"), self.assertRaises(ProviderUnavailable):
                    await provider.ainvoke([("human", "超出上限")])
        self.assertEqual(len(calls), llm.SESSION_LIMIT)
        url, payload = calls[0]
        self.assertEqual(url, llm.BASE_URL + "/chat/completions")
        self.assertEqual(payload["model"], api.CONFIG["chat"]["legacy_bailian_model"])
        self.assertEqual(payload["response_format"]["type"], "json_schema")
        self.assertIs(payload["response_format"]["json_schema"]["strict"], True)
        self.assertFalse(payload["enable_thinking"])

    async def test_untrusted_page_cannot_invoke_trial_and_label_is_escaped(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def fixture():
            yield AsyncMock()

        app = trial_app([], local_provider(), None, chat_session=fixture, label="模拟<script>")
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:55555"
        ) as client:
            page = await client.get("/")
            self.assertIn("模拟&lt;script&gt;", page.text)
            self.assertEqual((await client.get("/", headers={"host": "test.invalid"})).status_code, 400)
            for headers in [{}, {"origin": "http://test.invalid"}]:
                result = await client.post("/ask", json={"question": "合成演练"}, headers=headers)
                self.assertEqual(result.status_code, 403)
            app.state.chat.ainvoke.assert_not_awaited()
