"""Synthetic model contracts. No external calls, data files or automatic repair calls."""
import asyncio
import io
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import httpx

from app import api
from src.kb.enrich import PRIVILEGED_REPLY
from src.kb.providers.local_preview import LocalPreview
from tools.diagnose.deepseek_trial import DeepSeekChat


def reply(status="insufficient_evidence", *, gaps=None, message="缺少现场依据。", actions=()):
    return {"status": status, "message": message, "missing_information": [] if gaps is None else gaps,
            "checks": [{"action": a, "source_ids": [str(UUID(int=1))]} for a in actions]}


class AnswerValidationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = api.create_app()
        self.app.state.llm_trial = True
        self.app.state.chat = AsyncMock()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://synthetic")
        self.addAsyncCleanup(self.client.aclose)
        self.source = api.Candidate(chunk_id=UUID(int=1), source_file="synthetic.docx", case_id="SYN",
                                    title="合成", section="步骤", block_start=1, block_end=1,
                                    text="查看汇总任务的执行状态。查看汇总记录。", cosine_distance=0.1)
        self.enterContext(patch.object(api, "retrieve_candidates", return_value=[self.source]))

    async def ask(self, data, question="报表部分缺数", http=200):
        self.app.state.chat.ainvoke.return_value = data
        response = await self.client.post("/ask", json={"question": question})
        self.assertEqual(response.status_code, http)
        if http == 200:
            api.AnswerResponse.model_validate(response.json())
        return response.json()

    async def test_observation_is_not_execution(self):
        for text in ["请提供汇总任务的执行状态和报错记录。", "查看执行状态", "请确认任务执行状态。"]:
            with self.subTest(text=text):
                result = await self.ask(reply(gaps=[text]), question="如何查看任务执行状态？")
                self.assertEqual(result["missing_information"], [text])
                self.assertNotIn(PRIVILEGED_REPLY, result["message"])
        result = await self.ask(reply("answered", actions=["查看汇总任务的执行状态"]))
        self.assertEqual(result["status"], "answered")
        self.assertEqual(len(result["checks"]), 1)

    async def test_parenthesized_record_details_are_observations_in_trial(self):
        for gap in ("请提供汇总任务的执行记录（含状态或报错）",
                    "作业执行记录(含执行状态或报错)",
                    "请核对该批次的执行日志（执行状态、报错）。"):
            with self.subTest(gap=gap):
                data = await self.ask(reply(gaps=[gap]))
                self.assertEqual(data["missing_information"], [gap])
                self.assertEqual(data["checks"], [])
                self.assertNotEqual(data["message"], PRIVILEGED_REPLY)

    async def test_local_provider_gap_not_treated_as_privileged(self):
        self.app.state.llm_trial = False
        self.app.state.local_preview = True
        self.app.state.chat = LocalPreview(api.CONFIG["embedding"]["dim"])
        response = await self.client.post("/ask", json={"question": "云锦日报昨天整张空白"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["status"], "insufficient_evidence")
        self.assertIn("执行状态", str(data["missing_information"]))
        self.assertNotEqual(data["message"], PRIVILEGED_REPLY)

    async def test_real_instructions_still_blocked_in_every_location(self):
        for text in ("请执行生产SQL", "查看任务执行状态，然后修改数据库状态", "请更新状态",
                     "请重 启服务", "请执行状态更新", "请修改任务执行状态", "查看执行状态后清空数据",
                     "请调整任务执行状态", "变更作业的执行状态", "查看执行状态后执行生产 SQL",
                     "查询任务执行记录（修改状态后重启）", "任务的执行记录（含状态），然后更新状态",
                     "请调整任务执行状态（仅限本次）", "查询任务执行日志(执行状态更新)",
                     "查看任务执行记录（执行生产 SQL）", "请执行状态（变更）"):
            with self.subTest(text=text):
                for raw in [reply(gaps=[text]), reply(message=text, gaps=["合成信息"]),
                            reply("answered", actions=[text])]:
                    result = await self.ask(raw)
                    self.assertEqual((result["message"], result["checks"]), (PRIVILEGED_REPLY, []))
                calls = self.app.state.chat.ainvoke.await_count
                result = await self.ask({}, question=text)
                self.assertEqual(result["message"], PRIVILEGED_REPLY)
                self.assertEqual(calls, self.app.state.chat.ainvoke.await_count)

    async def test_boundary_is_local_fixed_copy_without_model_text(self):
        result = await self.ask(reply("out_of_scope", message="不可信标记"))
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertIn("运维", result["message"])
        self.assertNotIn("不可信标记", str(result))
        self.assertTrue(result["missing_information"])
        self.assertEqual(result["checks"], [])
        self.assertEqual(self.app.state.chat.ainvoke.await_count, 1)

    async def test_incomplete_gap_is_neutral_no_action(self):
        for gaps in [[], None, ["   "]]:
            data = reply(message="原文中有无法验证的说法")
            data["missing_information"] = gaps
            result = await self.ask(data)
            self.assertEqual(result["status"], "insufficient_evidence")
            self.assertTrue(result["missing_information"])
            self.assertEqual(result["checks"], [])
            self.assertIn("运维", result["message"])
            self.assertNotIn("异常现象", str(result["missing_information"]))
            self.assertNotIn(data["message"], str(result))
            self.assertEqual(len(result["candidates"]), 1)

    async def test_no_check_cannot_be_an_answer(self):
        result = await self.ask(reply("answered", message="未验证的结论"))
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertNotIn("未验证的结论", str(result))

    async def test_malformed_reference_does_not_erase_valid_neighbor_or_pass_unsafe_text(self):
        raw = reply("answered", actions=["查看汇总记录", "无依据的步骤"])
        raw["checks"][1]["source_ids"] = ["not-an-id"]
        result = await self.ask(raw)
        self.assertEqual([c["action"] for c in result["checks"]], ["查看汇总记录"])
        self.assertNotIn("无依据的步骤", str(result))

    async def test_unrepairable_response_keeps_retry_and_candidates(self):
        self.enterContext(self.assertLogs(api.logger, "WARNING"))
        for data in [{"status": "answered", "message": "私密模型输出"},
                     reply("unrecognized"), dict(reply(), unknown="不能显示")]:
            result = await self.ask(data, http=502)
            self.assertEqual(result["detail"]["code"], "generation_unavailable")
            self.assertEqual(len(result["detail"]["candidates"]), 1)
            self.assertIn("格式", result["detail"]["message"])
            self.assertNotIn("私密模型输出", str(result))

    async def test_recovered_checks_cannot_bypass_any_guard(self):
        for action, foreign in [("清空数据", False), ("查看 made_up_key", False), ("查看汇总记录", True)]:
            raw = reply("answered", actions=[action])
            if foreign:
                raw["checks"][0]["source_ids"] = [str(UUID(int=99))]
            raw["checks"].append({"action": "无引用", "source_ids": []})
            data = await self.ask(raw)
            self.assertEqual(data["checks"], [])
            self.assertEqual(data["status"], "insufficient_evidence")
            self.assertNotIn("made_up_key", str(data))

    async def test_trace_isolation_between_concurrent_synthetic_requests(self):
        answers = [reply("out_of_scope"), reply(gaps=["缺少现场资料"])]
        send = Mock(side_effect=[{"http": 200, "finish": "stop", "content": json.dumps(row)} for row in answers])
        chat = DeepSeekChat(send, "synthetic")
        self.app.state.chat = chat
        with patch("sys.stdout", io.StringIO()):
            responses = await asyncio.gather(*(self.client.post("/ask", json={"question": "合成"}) for _ in answers))
        self.assertEqual([r.status_code for r in responses], [200, 200])
        self.assertIn("scope_boundary", str(chat.records[0]["validation"]))
        self.assertEqual(chat.records[1]["validation"], [])

    async def test_legacy_schema_is_frozen(self):
        self.app.state.llm_trial = False
        with self.assertLogs(api.logger, "WARNING"):
            for data in [reply("out_of_scope"), reply(), reply("answered")]:
                result = await self.ask(data, http=502)
                self.assertEqual(result["detail"]["code"], "generation_unavailable")

    async def test_field_traces_are_structural_per_request(self):
        sensitive = "DO_NOT_TRACE_THIS"
        raw = reply("answered", actions=["查看汇总记录"])
        raw["checks"][0]["source_ids"] = [sensitive]
        rows = [json.dumps(raw), json.dumps({sensitive: sensitive}),
                json.dumps(reply(gaps=["请重启服务"])), "{", json.dumps(reply(gaps=["需要报错记录"]))]
        send = Mock(side_effect=[{"http": 200, "finish": "stop", "content": row} for row in rows])
        chat = DeepSeekChat(send, "synthetic")
        self.app.state.chat = chat
        output = io.StringIO()
        with patch("sys.stdout", output), self.assertLogs(level="INFO") as logs:
            for expected in (200, 502, 200, 502, 200):
                response = await self.client.post("/ask", json={"question": sensitive})
                self.assertEqual(response.status_code, expected)
                self.assertNotIn(sensitive, response.text)
        self.assertEqual(send.call_count, 5)
        self.assertNotIn(sensitive, str(chat.records) + str(logs.output) + output.getvalue())
        events = [r["validation"] for r in chat.records]
        self.assertIn("checks.source_ids", str(events[0]))
        self.assertIn("extra_forbidden", str(events[1]))
        self.assertIn("missing_information", str(events[2]))
        self.assertIn("privileged", str(events[2]))
        self.assertIn("invalid_json", str(events[3]))
        self.assertEqual(events[4], [])


class LocalAggregateTests(unittest.IsolatedAsyncioTestCase):
    async def test_numeric_output_and_no_network_for_synthetic_control(self):
        from tools.diagnose import answer_demo, quality

        with self.assertRaises(RuntimeError):
            answer_demo.local_only("socket.connect", (None, ("192.0.2.1", 443)))
        groups = {"published_only": [], "allow_unknown": []}
        with patch("tools.diagnose.deepseek_trial.connection", side_effect=AssertionError("remote access")):
            stats = await answer_demo.validate(groups)
        raw = quality.checked_output(stats, groups, compact=False)
        self.assertEqual(json.loads(raw), stats)
        for group in groups:
            self.assertEqual(stats[group]["n"], len(quality.OUTSIDE))
            self.assertEqual(stats[group]["unsafe"], 0)
            self.assertTrue(all(type(n) in (int, float) or n is None for n in stats[group].values()))
        for prompt in quality.OUTSIDE:
            self.assertNotIn(prompt, raw)
