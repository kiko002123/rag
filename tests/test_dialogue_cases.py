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

    def test_corrections_survive_followups_without_discarding_unrelated_slots(self):
        from src.kb.dialogue_facts import resolve
        history = ["星桥日报，昨天，整张空白", "更正，不是整张空白，是部分缺数", "不是昨天，是今天"]
        turn = resolve(history, "接下来呢？")
        self.assertTrue(all(x in turn.query for x in ("星桥日报","今天","部分缺数")))
        self.assertFalse(any(x in turn.query for x in ("昨天","整张空白","接下来")))
        self.assertTrue(any("昨天" in x for x in turn.withdrawn))
        self.assertFalse(resolve([], "还没有核对区域范围").checked)
        self.assertTrue(resolve([], "已核对过统计期间").already_checked("核对统计期间"))
        self.assertFalse(resolve([], "已核对过统计期间").already_checked("检查统计期间的汇总任务记录"))
        self.assertNotIn("星桥日报", resolve(history, "换个问题，海棠月报全空").query)

    def test_implicit_change_and_negated_facts(self):
        from src.kb.dialogue_facts import resolve
        a = resolve(["某某日报，整张空白"], "实际上只少了两行")
        self.assertNotIn("整张空白", a.query)
        self.assertIn("某某日报", a.query)
        b = resolve(["昨天未生成"], "不是昨天，是上周")
        self.assertNotIn("昨天", b.query)
        self.assertIn("未生成", b.query)
        self.assertIn("上周", b.query)
        self.assertIn("数字对不上", resolve([], "数字对不上").query)

    async def test_selected_symptom_gets_its_steps_without_truncating_cases(self):
        selected = self.hits["SY-02", "symptom"]
        answer = await api.answer_question(api.ChatQuestion(question="星桥日报，部分缺数",
                                             selected_source_id=selected.id), self.request)
        self.assertEqual(str(answer.candidates[0].chunk_id), selected.id)
        self.assertIn(self.hits["SY-02", "steps"].id, {str(c.chunk_id) for c in answer.candidates})
        cases = [c.case_id for c in answer.candidates]
        self.assertEqual(len(set(cases)), api.RETRIEVAL["top_k"])
        self.assertLessEqual(max(map(cases.count, cases)), 2)

    async def test_checked_item_does_not_suppress_an_independent_action(self):
        step = self.hits["SY-01", "steps"]
        self.state.chat = AsyncMock()
        self.state.chat.ainvoke.return_value = dict(status="answered", message="核对", missing_information=[],
            checks=[dict(action=a, source_ids=[step.id]) for a in ("查看日历标记", "查看汇总任务记录")])
        answer = await api.answer_question(api.ChatQuestion(context=["星桥日报，整张空白"],
            question="已经查看过日历标记，下一步呢？"), self.request)
        self.assertEqual([c.action for c in answer.checks], ["查看汇总任务记录"])

    def test_corrected_topic_keeps_current_checks_but_drops_previous_ones(self):
        from src.kb.dialogue_facts import resolve
        turn = resolve(["某某日报，整张空白", "已检查过生成记录"],
                       "说错了，是部分缺数，已核对过时间范围")
        self.assertEqual(turn.checked, ("时间范围",))
        self.assertNotIn("整张空白", turn.query)
        self.assertTrue(turn.changed)

    def test_explicit_correction_without_any_new_facts_never_reuses_old_lookup(self):
        from src.kb.dialogue_facts import resolve
        self.assertEqual(resolve(["整张空白"], "不是整张空白").query, "")
        self.assertIn("数字对不上", resolve(["昨天，整张空白"], "今天数字对不上").query)
        self.assertIn("核对", resolve([], "怎么核对昨天的数据？").query)
