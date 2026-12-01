import io
import json
import struct
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import Mock, patch

import yaml
from docx import Document

from src.kb.connectors import ConnectorError
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import load_processing
from src.kb.ocr import OcrResult, Tesseract, parse_tsv
from src.kb.sync import prepare_source, preview


TSV_HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


def png(width=400, height=100):
    def section(kind, value):
        return struct.pack(">I", len(value)) + kind + value + struct.pack(">I", zlib.crc32(kind + value))

    return (b"\x89PNG\r\n\x1a\n" + section(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + section(b"IDAT", zlib.compress((b"\0" + bytes([240]) * width) * height)) + section(b"IEND", b""))


def write_word(path, image=None):
    document = Document()
    document.add_heading("文档属性", 1)
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "发布状态", "已发布"
    document.add_heading("核对步骤", 1)
    document.add_paragraph("查看试验装置读数。")
    if image:
        document.add_picture(io.BytesIO(image))
        document.add_picture(io.BytesIO(image))
    document.save(path)


class OcrTests(unittest.TestCase):
    def test_tsv_reassembles_chinese_words_and_preserves_error_code(self):
        rows = [f"5\t1\t1\t1\t1\t{i}\t0\t0\t5\t5\t{confidence}\t{token}"
                for i, (token, confidence) in enumerate((("错", 90), ("误", 92), ("HTTP", 94), ("413", 96)), 1)]
        self.assertEqual(parse_tsv((TSV_HEADER + "\n".join(rows)).encode()), OcrResult("recognized", "错误 HTTP 413", 93.0))

    def test_timeout_is_a_fixed_status_without_raw_engine_output(self):
        image = Mock(mime="image/png", content=png())
        runner = Tesseract(Path("fake-tesseract"))
        with patch("src.kb.ocr.subprocess.run", side_effect=subprocess.TimeoutExpired("exec", 1, stderr=b"secret")):
            self.assertEqual(runner.recognize(image), OcrResult("timeout"))

    def test_cli_engine_requires_both_language_files(self):
        with patch("src.kb.ocr.os.environ", {}), \
             patch("src.kb.ocr.shutil.which", return_value="local-engine"), \
             patch("src.kb.ocr.subprocess.run", return_value=Mock(returncode=0, stdout=b"List\neng\n")):
            with self.assertRaisesRegex(ConnectorError, "ocr_language_data_missing"):
                Tesseract.from_environment()

    def test_reviewed_ocr_is_a_search_clue_and_does_not_become_citable_text(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            writing = root / "sample.docx"
            write_word(writing, png(width=600, height=48))
            source = SourcePolicy(id="ocr", type="local_folder", path=path, doc_type="case",
                                  permission_mode="all_visible", confirmed_by="synthetic")
            engine = Mock(signature="fixture-engine", max_images=8)
            engine.recognize.return_value = OcrResult("recognized", "试验报错 HTTP 413", 91.0)
            connector = LocalFolder()
            draft = {}
            report = preview(connector, source, load_processing(ocr=engine), ocr_drafts=draft)
            self.assertEqual(engine.recognize.call_count, 1)
            result, = report["documents"]
            self.assertFalse(result["eligible"])
            self.assertNotIn("HTTP 413", json.dumps(report, ensure_ascii=False))
            evidence, = result["image_status"]["review_items"]
            self.assertEqual(evidence["ocr_status"], "ready_for_review")
            document_id, digest = result["document_id"], evidence["digest"]
            self.assertEqual(draft[document_id]["images"][digest]["text"], "试验报错 HTTP 413")
            approval = root / "approved.yaml"
            approval.write_text(yaml.safe_dump({"documents": {document_id: {
                "content_hash": result["review_content_hash"], "ocr_text": {digest: "试验报错 HTTP 413"}}}}),
                                encoding="utf-8")
            prepared, = prepare_source(connector, source, connector.scan(source).refs, load_processing(approval))
            self.assertTrue(prepared.eligible)
            block, = prepared.blocks
            self.assertIn("HTTP 413", block.embedding_text)
            self.assertNotIn("HTTP 413", block.text)
            self.assertEqual(block.metadata["ocr_image_clues"][0]["digest"], digest)
            changed = Document(writing)
            changed.add_paragraph("观察另外一处读数。")
            changed.save(writing)
            outdated, = prepare_source(connector, source, connector.scan(source).refs, load_processing(approval))
            self.assertFalse(outdated.eligible)
            self.assertFalse(outdated.blocks)

    def test_unapproved_sensitive_ocr_stays_out_of_drafts(self):
        with tempfile.TemporaryDirectory() as path:
            write_word(Path(path) / "sample.docx", png())
            source = SourcePolicy(id="ocr", type="local_folder", path=path, doc_type="case",
                                  permission_mode="all_visible", confirmed_by="synthetic", redaction="mask_known")
            engine = Mock(signature="fixture-engine", max_images=8)
            engine.recognize.return_value = OcrResult("recognized", "密码：synthetic-test-value", 93.0)
            drafts = {}
            report = preview(LocalFolder(), source, load_processing(ocr=engine), ocr_drafts=drafts)
            self.assertFalse(drafts)
            self.assertNotIn("synthetic-test-value", json.dumps(report, ensure_ascii=False))
            self.assertIn("sensitive_requires_review", report["documents"][0]["issues"])

    def test_preview_indexes_unreviewed_image_as_a_clue_without_publishing_ocr_text(self):
        with tempfile.TemporaryDirectory() as path:
            write_word(Path(path) / "sample.docx", png())
            source = SourcePolicy(id="ocr", type="local_folder", path=path, doc_type="case",
                                  permission_mode="all_visible")
            engine = Mock(signature="fixture-engine", max_images=8)
            engine.recognize.return_value = OcrResult("recognized", "试验报错 HTTP 413", 91.0)
            connector = LocalFolder()
            prepared, = prepare_source(connector, source, connector.scan(source).refs,
                                       load_processing(ocr=engine, block_review=True))
            self.assertTrue(prepared.eligible)
            self.assertEqual(prepared.report["image_status"]["embedded"], 2)
            self.assertEqual(prepared.report["image_status"]["pending_review"], 1)
            self.assertEqual(engine.recognize.call_count, 1)
            block, = prepared.blocks
            self.assertIn("HTTP 413", block.embedding_text)
            self.assertNotIn("HTTP 413", block.text)
            self.assertIn("图示说明为自动生成，请核对原图", block.text)
            self.assertFalse(prepared.ocr_drafts)
