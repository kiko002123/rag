import json
import tempfile
import unittest
from pathlib import Path

from docx import Document

from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import load_processing
from src.kb.providers.local_preview import LocalPreview
from src.kb.sync import prepare_source


def synthetic_case(path: Path):
    word = Document()
    word.add_paragraph("合成仪表巡检", style="Title")
    word.add_heading("文档属性", 1)
    table = word.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "发布状态"
    table.rows[0].cells[1].text = "已发布"
    word.add_heading("处理步骤", 1)
    word.add_paragraph("核对模拟转轴的刻线。")
    word.add_paragraph("演练口令：CHECK_ONLY_FAKE_SENTINEL")
    word.add_paragraph("观察校验指示灯。")
    word.add_paragraph("改库后补录模拟记录。")
    return word


class PreviewBlockTests(unittest.TestCase):
    def test_only_sensitive_block_is_quarantined_and_privileged_detail_never_leaves_prepare(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.docx"
            synthetic_case(path).save(path)
            source = SourcePolicy(id="preview-test", type="local_folder", path=folder, doc_type="case",
                                  permission_mode="all_visible")
            connector = LocalFolder()
            documents = prepare_source(connector, source, connector.list_documents(source),
                                       load_processing(block_review=True))
            document, = documents
            self.assertTrue(document.eligible)
            self.assertEqual(len(document.quarantined), 1)
            self.assertEqual(document.quarantined[0]["state"], "quarantined")
            self.assertNotIn("CHECK_ONLY_FAKE_SENTINEL", repr(document))
            self.assertNotIn("补录模拟记录", repr(document.blocks) + repr(document.parents))
            joined = "\n".join(block.text for block in document.blocks)
            self.assertIn("核对模拟转轴的刻线", joined)
            self.assertIn("观察校验指示灯", joined)
            self.assertIn("需有权限人员在原系统办理", joined)


class PreviewAnswerTests(unittest.IsolatedAsyncioTestCase):
    report = "演练月度对账汇总表"
    evidence = {"id": "empty-case", "title": report, "section": "处理步骤",
                "text": "适用条件：采集已完成且报表整张空白。\n核对演练批次存档与统计月份是否一致。"}

    async def ask(self, question, candidates, context=None):
        payload = {"question": question, "sources": candidates,
                   "earlier_user_messages": context or ["报表没数据，怎么查？"]}
        return await LocalPreview(512).ainvoke([("human", f"问题\n{json.dumps(payload, ensure_ascii=False)}\n")])

    async def test_period_does_not_need_to_match_the_case_word_for_word(self):
        for period in ("2026-10月", "2026年10月", "2026-10-01"):
            with self.subTest(period=period):
                answer = await self.ask(f"{self.report}，{period}，整张空白", [self.evidence])
                self.assertEqual(answer["status"], "answered")
                self.assertEqual(answer["checks"], [{"action": "核对演练批次存档与统计月份是否一致",
                                                      "source_ids": ["empty-case"]}])

    async def test_follow_up_uses_report_and_period_from_previous_messages(self):
        answer = await self.ask("整张空白", [self.evidence],
                                ["报表没数据，怎么查？", f"{self.report}，2026-10月"])
        self.assertEqual(answer["status"], "answered")

    async def test_similar_cases_cannot_substantiate_the_answer_for_this_report_and_scene(self):
        partial = {**self.evidence, "id": "partial-case",
                   "text": "适用条件：部分缺数。\n不适用：整张空白。\n核对缺数分组。"}
        other = {**self.evidence, "id": "other-report", "title": "演练月度入账汇总表",
                 "text": self.evidence["text"] + "\n图示说明为自动生成，请核对原图"}
        answer = await self.ask(f"{self.report}，2026-10月，整张空白", [partial, other])
        self.assertEqual(answer["status"], "insufficient_evidence")
        self.assertEqual(answer["checks"], [])
        for fact in (self.report, "2026-10月", "整张空白"):
            self.assertIn(fact, answer["message"])
        self.assertNotIn("图示说明", answer["message"])
        self.assertIn("取数规则", "".join(answer["missing_information"]))
        self.assertIn("生成任务", "".join(answer["missing_information"]))

    async def test_literal_error_code_still_requires_textual_evidence(self):
        question = f"{self.report}，2026-10月，整张空白，报错 HTTP 413"
        answer = await self.ask(question, [self.evidence])
        self.assertEqual(answer["status"], "insufficient_evidence")
        exact = {**self.evidence, "text": self.evidence["text"] + "\n任务报错 HTTP 413。"}
        answer = await self.ask(question, [exact])
        self.assertEqual(answer["status"], "answered")


if __name__ == "__main__":
    unittest.main()
