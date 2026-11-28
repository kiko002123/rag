import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from scripts.p2_fixtures import make_fixtures
from src.kb.chunking import cut_section
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import action_risk, conditions, load_processing
from src.kb.parsing.word import WordBlock
from src.kb.sync import preview


class EnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.processing = load_processing()

    def test_risk_uses_the_most_restrictive_action_in_a_section(self):
        for text, expected in (
            ("核对报表日期，再查看日志。", "read_only"),
            ("先查看原记录，然后执行冲正。", "needs_privilege"),
            ("联系供应商提供现场信息。", "external_contact"),
            ("执行现场处置。", "needs_privilege"),
            ("这份文档用于解释名词。", "none"),
        ):
            with self.subTest(text=text):
                self.assertEqual(action_risk(text, self.processing), expected)

    def test_conditions_separate_scope_from_exclusion(self):
        chunks = [SimpleNamespace(text="适用于同一网关多个测点离线。仅单个测点离线时不适用。")]
        applies, excluded = conditions(chunks)
        self.assertEqual(applies, ("适用于同一网关多个测点离线",))
        self.assertEqual(excluded, ("仅单个测点离线时不适用",))

    def test_chunks_keep_numbered_groups_and_section_local_ids(self):
        key = (("处理步骤", 1),)
        inputs = [WordBlock(key, 7, "list", "核对仪表。" * 190, 0),
                  WordBlock(key, 8, "list", "查看指示灯。", 1),
                  WordBlock(key, 9, "paragraph", "记录结果。" * 175)]
        before = cut_section("doc", key, inputs, self.processing)
        after = cut_section("doc", key, [WordBlock(key, b.position + 2, b.kind, b.text, b.list_level)
                                         for b in inputs], self.processing)
        self.assertEqual(len(before), 2)
        self.assertEqual([chunk.id for chunk in before], [chunk.id for chunk in after])
        self.assertEqual((before[0].start, before[0].end), (7, 8))
        self.assertIn("查看指示灯", before[0].text)
        self.assertEqual(Counter(chunk.parent_id for chunk in before), {before[0].parent_id: 2})

    def test_long_prose_and_atomic_rows_use_distinct_limits(self):
        key = (("处理步骤", 1),)
        prose = cut_section("doc", key, [WordBlock(key, 1, "paragraph", "先观察仪表。" * 240)], self.processing)
        self.assertTrue(all(len(chunk.text) <= 1000 and chunk.split_reason is None for chunk in prose))
        row = cut_section("doc", key, [WordBlock(key, 1, "table_row", "确认显示。" * 505)], self.processing)
        self.assertEqual(len(row), 2)
        self.assertTrue(all(len(chunk.text) <= 2500 and chunk.split_reason == "oversize_atomic" for chunk in row))

    def test_preview_filters_decoration_and_preserves_explicit_release_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_fixtures(root)
            source = SourcePolicy(id="synthetic", type="local_folder", path=str(root), doc_type="case",
                                  permission_mode="all_visible", confirmed_by="synthetic operator")
            report = preview(LocalFolder(), source, self.processing)
            decorated = next(doc for doc in report["documents"] if doc["images"])
            self.assertEqual(decorated["image_status"]["filtered_decoration"], 1)
            self.assertEqual(decorated["image_status"]["pending_review"], 0)
            self.assertEqual(decorated["issues"], ["release_gate"])
            override = source.model_copy(update={"release_gate": "allow_unknown"})
            revised = preview(LocalFolder(), override, self.processing)
            decorated = next(doc for doc in revised["documents"] if doc["images"])
            self.assertTrue(decorated["eligible"])
            self.assertNotEqual(report["approval_id"], revised["approval_id"])


if __name__ == "__main__":
    unittest.main()
