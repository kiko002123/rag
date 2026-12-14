"""Synthetic-only DeepSeek protocol tests. No SSH, local credentials or model traffic."""
import io
import json
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

import httpx

from app import api
from src.kb.domain import ProviderUnavailable
from tools.diagnose import deepseek_remote as remote
from tools.diagnose.deepseek_trial import BASE_URL, DeepSeekChat, request_body


MESSAGES = [("system", "合成规则"), ("human", "虚构问题")]
MODEL = "deepseek-v4.1-flash-1017"
ENV = ('AI_PROVIDER="deepseek"\nAI_API_KEY=placeholder\nAI_EMBEDDING_MODEL=local\n'
       f'AI_MODEL={MODEL}\nAI_BASE_URL=https://api.aihubs.vip/v1\n')
ANSWER = {"status": "clarify", "message": "需要确认现象", "checks": [], "missing_information": ["哪张报表？"]}


class DeepSeekTrialTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Keep injected HTTP errors out of operator-facing live request counts.
        self.enterContext(patch("tools.diagnose.deepseek_trial.print", create=True))

    def test_provider_contract(self):
        body = request_body(MESSAGES, MODEL)
        self.assertEqual(body["model"], MODEL)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("enable_thinking", body)
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        self.assertIn("missing_information", body["messages"][0]["content"])
        self.assertNotIn("api_key", body)

    def test_provider_mismatch_or_missing_secret_stops_before_generation(self):
        for data in (ENV.replace('"deepseek"', 'other'), ENV.replace('AI_API_KEY=placeholder', ''),
                     ENV.replace('AI_MODEL=', 'NOT_MODEL='), ENV.replace('AI_BASE_URL=', 'NOT_BASE_URL='),
                     ENV.replace('api.aihubs.vip', 'api.deepseek.com'), ENV.replace('https:', 'http:'),
                     ENV.replace('api.aihubs.vip', 'api.aihubs.vip.example.invalid'),
                     ENV.replace('api.aihubs.vip', 'other@api.aihubs.vip'),
                     ENV + "AI_API_URL=https://example.invalid", ENV + "AI_MODEL=second"):
            with self.assertRaises(ValueError):
                remote.settings(io.StringIO(data), BASE_URL)
        self.assertEqual(remote.settings(io.StringIO(ENV), BASE_URL), ("placeholder", BASE_URL, MODEL))

    def test_model_comes_from_server_and_requires_no_code_change(self):
        key, url, model = remote.settings(io.StringIO(ENV.replace(MODEL, "deepseek-new")), BASE_URL)
        self.assertEqual(request_body(MESSAGES, model)["model"], "deepseek-new")
        self.assertEqual(url, "https://api.aihubs.vip/v1")

    def test_relay_redirect_cannot_forward_authorization(self):
        with patch.object(remote.http.client, "HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 307
            result = remote.generate("placeholder", BASE_URL, request_body(MESSAGES, MODEL))
            self.assertEqual(result, {"http": 307})
            connection.return_value.request.assert_called_once()

    def test_remote_pins_origin_and_never_relays_error_body(self):
        with patch.object(remote.http.client, "HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 401
            response.read.return_value = b"sensitive-error"
            result = remote.generate("placeholder", BASE_URL, request_body(MESSAGES, MODEL))
            self.assertEqual(connection.call_args.args[0], "api.aihubs.vip")
            self.assertEqual(connection.return_value.request.call_args.args, ("POST", "/v1/chat/completions"))
            self.assertEqual(result, {"http": 401})
            self.assertNotIn("placeholder", str(result))

    def test_no_hidden_analysis_or_key_in_reply(self):
        with patch.object(remote.http.client, "HTTPSConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({
                "choices": [{"finish_reason": "stop", "message": {
                    "content": json.dumps(ANSWER), "reasoning_content": "not for output"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 4}, "model": "deepseek-example"
            }).encode()
            result = remote.generate("placeholder", BASE_URL, request_body(MESSAGES, MODEL))
            self.assertEqual(json.loads(result["content"]), ANSWER)
            self.assertNotIn("not for output", str(result))
            self.assertEqual(result["usage"]["completion_tokens"], 4)

    async def test_empty_or_invalid_content_is_not_retried(self):
        for content in ["   ", "{", "null"]:
            send = Mock(return_value={"http": 200, "content": content, "finish": "stop"})
            with self.assertRaises(ProviderUnavailable):
                await DeepSeekChat(send, MODEL).ainvoke(MESSAGES)
            send.assert_called_once()

    async def test_request_limit_includes_failures(self):
        send = Mock(return_value={"http": 200, "finish": "stop", "content": " "})
        chat = DeepSeekChat(send, MODEL, limit=1)
        for _ in range(2):
            with self.assertRaises(ProviderUnavailable):
                await chat.ainvoke(MESSAGES)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(len(chat.records), 1)

    async def test_unauthorized_request_stops_session_and_explains_why(self):
        send = Mock(return_value={"http": 401, "content": "do-not-echo"})
        app = api.create_app()
        app.state.llm_trial = True
        app.state.chat = DeepSeekChat(send, MODEL)
        row = api.Candidate(chunk_id=UUID(int=1), title="合成", case_id="SYN", section="操作",
                            source_file="synthetic.docx", text="核对图例", block_start=1, block_end=1,
                            cosine_distance=0.1)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://synthetic") as client:
            with patch.object(api, "retrieve_candidates", return_value=[row]), self.assertLogs(level="WARNING"):
                for _ in range(2):
                    response = await client.post("/ask", json={"question": "报表没数据，怎么查？"})
                    self.assertEqual(response.status_code, 502)
                    detail = response.json()["detail"]
                    self.assertIn("DeepSeek 认证失败", detail["message"])
                    self.assertEqual(len(detail["candidates"]), 1)
                    self.assertNotIn("do-not-echo", response.text)
        send.assert_called_once()
        self.assertEqual(len(app.state.chat.records), 1)

    async def test_actual_schema_consumed(self):
        send = Mock(return_value={"http": 200, "content": json.dumps(ANSWER), "finish": "stop"})
        chat = DeepSeekChat(send, MODEL)
        self.assertEqual(await chat.ainvoke(MESSAGES), ANSWER)
        self.assertNotIn("虚构问题", str(chat.records))
