"""Synthetic-only regression cases for the approved second dialogue step."""
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app import api
from app.dialogue import effective
from src.kb.retrieval import QueryScope
from tools.diagnose.corpus import MemoryIndex, attach, local_provider, prepare_both, synthetic


class CaseDialogue(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            synthetic(Path(tmp))
            cls.docs = prepare_both(Path(tmp))["published_only"]

    def setUp(self):
        self.provider = local_provider()
        self.index = MemoryIndex(self.docs, self.provider)
        self.state = SimpleNamespace()
        attach(self.state, self.index, self.provider)
        self.engine = self.state.retrieval
        self.request = SimpleNamespace(app=SimpleNamespace(state=self.state))
        self.hits = {(r.metadata["case_id"], r.metadata["section_kind"]):r for r in self.index.rows.values()}

    async def test_fill_even_when_steps_are_outside_recall(self):
        symptom = self.hits["SY-02","symptom"]
        steps = self.hits["SY-02","steps"]
        self.index.vector = AsyncMock(return_value=[symptom, self.hits["SY-01","steps"]])
        self.index.keyword = AsyncMock(return_value=[])
        found = await self.engine.search("合成", [1.0], limit=1)
        self.assertEqual([r.id for r in found.chunks], [symptom.id, steps.id])
        self.assertIn(steps.id, found.parents)
        self.assertEqual(effective(self.state)["case_backfill"], "steps")
        self.engine.config = self.engine.config.model_copy(update={"case_backfill":"off"})
        old = await self.engine.search("合成", [1.0], limit=1)
        self.assertEqual([r.id for r in old.chunks], [symptom.id])

    async def test_wrong_scope_and_unrelated_steps_do_not_fill(self):
        symptom = self.hits["SY-02","symptom"]
        step = self.hits["SY-02","steps"]
        self.assertFalse(await self.index.related_steps([symptom], QueryScope(system="另一个系统")))
        held = self.index.without(symptom.metadata["kb_document_id"])
        self.assertFalse(await held.related_steps([symptom], QueryScope()))
        for change in ({"kb_document_id":"different"}, {"kb_source_id":"different"},
                       {"source_version":"previous"}, {"section":"其他场景 / 处理步骤"}):
            self.index.rows[step.id] = replace(step, metadata={**step.metadata, **change})
            self.assertFalse(await self.index.related_steps([symptom], QueryScope()))

    async def test_correction_replaces_selected_case_and_retrieves_action(self):
        question = api.ChatQuestion(question="说错了，星桥日报不是整张空白，只有西区少了几条记录。",
                                    context=["报表没数据，怎么查？", "星桥日报，昨天，整张空白"],
                                    selected_source_id=self.hits["SY-01","symptom"].id)
        self.provider.aembed_query = AsyncMock(wraps=self.provider.aembed_query)
        self.state.chat = AsyncMock()
        self.state.chat.ainvoke.return_value = dict(status="clarify",message="核对",checks=[],missing_information=["范围？"])
        answer = await api.answer_question(question, self.request)
        query = self.provider.aembed_query.await_args.args[0]
        self.assertIn("昨天", query)
        self.assertIn("西区", query)
        self.assertNotIn("整张空白", query)
        self.assertNotIn("报表没数据", query)
        prompt = json.loads(self.state.chat.ainvoke.await_args.args[0][1][1].split("\n")[1])
        self.assertNotIn("selected_source_id", prompt)
        self.assertNotIn("整张空白", str(prompt.get("earlier_user_messages", [])))
        self.assertEqual(answer.candidates[0].case_id, "SY-02")
        self.assertIn(("SY-02","处理步骤"), [(c.case_id,c.section) for c in answer.candidates[:3]])
        self.assertLessEqual(len({c.case_id for c in answer.candidates}), 3)

    async def test_checked_action_removed_without_losing_new_action(self):
        step = self.hits["SY-02","steps"]
        self.state.chat = AsyncMock()
        self.state.chat.ainvoke.return_value = dict(status="answered",message="继续核对",missing_information=[],
            checks=[dict(action="核对星桥日报西区的区域筛选范围", source_ids=[step.id])])
        reply = await api.answer_question(api.ChatQuestion(context=["星桥日报，西区部分缺数"],
            question="已经核对过区域筛选范围，结果正常。接下来呢？"),self.request)
        self.assertEqual(reply.checks, [])
        self.assertEqual(reply.status, "insufficient_evidence")
        self.assertIn("核对", reply.message)
