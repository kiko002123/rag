import asyncio
import os
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import yaml
from docx import Document
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine

from app.api import Candidate, create_app
from app.pilot_config import ROOT
from scripts import auto_sync
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import IMAGE_REVIEW_NOTICE, load_processing
from src.kb.ocr import OcrResult, auto_approval_threshold
from src.kb.postgres_sync import database_url, synchronize_postgres
from src.kb.sync import prepare_source, source_report
from test_p3_ocr import png, write_word
from test_p3_postgres import Models


def policy(folder, **overrides):
    values = dict(id="synthetic-" + uuid4().hex, type="local_folder", path=str(folder),
                  permission_mode="all_visible", doc_type="case")
    return SourcePolicy(**(values | overrides))


def word(path, *paragraphs, release="已发布"):
    doc = Document()
    doc.add_heading("文档属性", 1)
    row = doc.add_table(rows=1, cols=2).rows[0]
    row.cells[0].text, row.cells[1].text = "发布状态", release
    doc.add_heading("处理步骤", 1)
    for paragraph in paragraphs:
        doc.add_paragraph(paragraph)
    doc.save(path)


class AutoPreparationTests(unittest.TestCase):
    def test_optional_container_worker_can_copy_its_runtime_inputs(self):
        included = set((ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines())
        for path in ("config/chunking.yaml", "config/retrieval.yaml", "config/lexicon.txt", "scripts/auto_sync.py",
                     "scripts/knowledge_gap_report.py"):
            self.assertIn("!" + path, included)
        compose = yaml.safe_load((ROOT / "compose.yaml").read_bytes())
        worker = compose["services"]["auto-sync"]
        self.assertEqual(worker["profiles"], ["auto-sync"])
        mount, = [entry for entry in worker["volumes"] if isinstance(entry, dict)]
        self.assertTrue(mount["read_only"])
        self.assertFalse(mount["bind"]["create_host_path"])

    def test_published_only_expiry_parse_failure_duplicate_and_block_isolation(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            word(folder / "safe.docx", "核对演练水位", "密码：FAKE-PRIVATE")
            word(folder / "copy.docx", "核对演练水位")
            word(folder / "draft.docx", "核对演练温度", release="草稿")
            word(folder / "unknown.docx", "核对演练温度", release="未知")
            word(folder / "risky.docx", "执行冲正并补录")
            word(folder / "expired.docx", "核对演练电压")
            old = time.time() - 172800
            os.utime(folder / "expired.docx", (old, old))
            (folder / "broken.docx").write_bytes(b"synthetic invalid Word")
            source = policy(folder, release_gate="allow_unknown", max_age_days=1)
            connector = LocalFolder()
            catalog = connector.scan(source)
            rules = load_processing(auto_admission=True)
            docs = {doc.ref.external_id: doc for doc in prepare_source(connector, source, catalog.refs, rules)}
            self.assertTrue(docs["safe.docx"].eligible)
            self.assertEqual(len(docs["safe.docx"].quarantined), 1)
            self.assertNotIn("FAKE-PRIVATE", repr(docs["safe.docx"].blocks))
            self.assertIn("near_duplicate", docs["copy.docx"].report["pending_issues"])
            for filename, reason in (("draft", "release_gate"), ("unknown", "release_gate"), ("risky", "high_risk_action"),
                                     ("expired", "expired"), ("broken", "word_parse_failed")):
                self.assertFalse(docs[f"{filename}.docx"].eligible)
                self.assertIn(reason, docs[f"{filename}.docx"].issues)
            report = source_report(source, catalog, list(docs.values()), sampled=False, processing=rules)
            reasons = {reason for row in report["review_queue"]["items"] for reason in row["reasons"]}
            self.assertTrue({"near_duplicate", "sensitive_requires_review", "word_parse_failed"} <= reasons)

    def test_ocr_threshold_is_inclusive_and_only_safe_high_confidence_text_is_searchable(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            for name, size in (("a", 300), ("b", 320), ("c", 340)):
                write_word(folder / f"{name}.docx", png(width=size))
            engine = Mock(signature="synthetic-ocr", max_images=8)
            engine.recognize.side_effect = [OcrResult("recognized", "合成线索 ZX75", 75.0),
                                            OcrResult("recognized", "合成低分 ZX74", 74.9),
                                            OcrResult("recognized", "口令：FAKE-OCR-SECRET", 99.0)]
            source = policy(folder)
            connector = LocalFolder()
            rules = load_processing(auto_admission=True, ocr=engine)
            high, low, sensitive = prepare_source(connector, source, connector.list_documents(source), rules)
            for item in (high, low, sensitive):
                self.assertTrue(item.eligible)
                self.assertIn("查看试验装置读数", item.blocks[0].text)
            self.assertEqual(high.report["image_status"]["ocr_counts"], {"auto_approved": 1})
            self.assertEqual(high.report["image_status"]["pending_review"], 0)
            self.assertIn("ZX75", high.blocks[0].embedding_text)
            self.assertIn(IMAGE_REVIEW_NOTICE, high.blocks[0].text)
            self.assertNotIn("ZX75", high.blocks[0].text)
            self.assertEqual(low.report["image_status"]["ocr_counts"], {"low_confidence": 1})
            self.assertNotIn("ZX74", low.blocks[0].embedding_text)
            self.assertEqual(sensitive.report["image_status"]["ocr_counts"], {"sensitive": 1})
            self.assertNotIn("FAKE-OCR-SECRET", repr(sensitive.blocks))
        self.assertEqual(auto_approval_threshold("75"), 75.0)
        for invalid in ("NaN", "-1", "101"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                auto_approval_threshold(invalid)


class AutoBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_unreviewed_image_only_citation_cannot_support_a_check(self):
        chunk = Candidate(chunk_id=uuid4(), source_file="synthetic.docx", case_id="SYN", title="Synthetic",
                          section="正文", block_start=1, block_end=1, text=IMAGE_REVIEW_NOTICE, cosine_distance=0.1)
        app = create_app()
        app.state.chat = SimpleNamespace(ainvoke=AsyncMock(return_value={
            "status": "answered", "message": "合成模型回答", "missing_information": [],
            "checks": [{"action": "核对试验仪表。", "source_ids": [str(chunk.chunk_id)]}],
        }))
        with patch("app.api.retrieve_candidates", new_callable=AsyncMock, return_value=[chunk]):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline.test") as client:
                answer = (await client.post("/ask", json={"question": "查找合成线索"})).raise_for_status().json()
        self.assertEqual((answer["status"], answer["checks"]), ("insufficient_evidence", []))
        self.assertEqual(answer["message"], IMAGE_REVIEW_NOTICE)

    async def test_batch_sums_results_and_keeps_a_failed_source_isolated(self):
        first, second = policy("fixture-a"), policy("fixture-b")
        report = {"status": "synchronized", "sync": {"created": 2, "updated": 3, "unchanged": 4, "withdrawn": 1},
                  "counts": {"inspected": 9, "eligible": 7}, "review_queue": {"total": 2},
                  "documents": [{"image_status": {"ocr_counts": {"low_confidence": 2}}}]}
        config = SimpleNamespace(embeddings=lambda: "embedding", embedding_model="synthetic", embedding_dimensions="512")
        with patch.object(auto_sync, "synchronize_postgres", new_callable=AsyncMock,
                          side_effect=[ValueError("private diagnostic"), report]) as sync:
            result = await auto_sync.run_batch(None, config, [first, second], load_processing(auto_admission=True),
                                               production_database="rag")
        self.assertEqual(sync.await_count, 2)
        self.assertEqual(result["totals"], {"created": 2, "updated": 1, "skipped": 6, "withdrawn": 1, "alerts": 5})
        self.assertEqual(result["sources"][1]["ocr"], {"low_confidence": 2})
        self.assertNotIn("private diagnostic", repr(result))

    async def test_interval_runs_serial_batches_and_once_returns_after_one(self):
        batch = AsyncMock(side_effect=[0, 0, InterruptedError()])
        with patch.object(auto_sync.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            self.assertEqual(await auto_sync.schedule(batch, None), 0)
            with self.assertRaises(InterruptedError):
                await auto_sync.schedule(batch, 5)
            sleep.assert_awaited_once_with(5)
        self.assertEqual(batch.await_count, 3)


@unittest.skipUnless(os.environ.get("RAG_P3_TEST_DATABASE_URL"), "isolated PostgreSQL test DB not supplied")
class AutoIncrementalTests(unittest.TestCase):
    def test_no_op_avoids_preparation_and_changed_source_updates_or_withdraws(self):
        asyncio.run(self.exercise(), loop_factory=asyncio.SelectorEventLoop)

    async def exercise(self):
        engine = create_async_engine(database_url(os.environ["RAG_P3_TEST_DATABASE_URL"]), hide_parameters=True)
        models = Models(512)
        try:
            with TemporaryDirectory() as directory:
                folder = Path(directory)
                path = folder / "synth.docx"
                word(path, "核对合成水位记录。")
                source, connector = policy(folder), LocalFolder()
                rules = load_processing(auto_admission=True)

                async def sync():
                    return await synchronize_postgres(engine, connector, source, rules, None, embeddings=models,
                                                      model=source.id, dimensions=512)

                first = await sync()
                self.assertEqual(first["approval_actor"], "system:auto-sync")
                self.assertTrue(first["approval_id"])
                self.assertEqual((first["sync"]["created"], first["sync"]["updated"]), (1, 1))
                with patch("src.kb.postgres_sync.prepare_source", side_effect=AssertionError("unexpected reparse")):
                    again = await sync()
                self.assertTrue(again["cached"])
                self.assertEqual(again["sync"]["unchanged"], 1)
                word(path, "核对变更后的合成水位记录和采样记录。")
                edited = await sync()
                self.assertEqual((edited["sync"]["created"], edited["sync"]["updated"]), (0, 1))
                path.unlink()
                withdrawn = await sync()
                self.assertEqual(withdrawn["sync"]["withdrawn"], 1)
                self.assertEqual(withdrawn["sync"]["active_blocks"], 0)
        finally:
            await engine.dispose()
