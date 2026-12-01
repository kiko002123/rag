import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.api import Candidate, create_app
from scripts.knowledge_gap_report import build_report
from src.kb.telemetry import EventLog


class AskTelemetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_records_status_profile_scores_and_a_redacted_bounded_question(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            terms = folder / "local-terms.txt"
            terms.write_text("合成客户甲\n", encoding="utf-8")
            events = folder / "events.jsonl"
            app = create_app()
            app.state.telemetry = EventLog(events, terms)
            chunk = self.candidate()
            app.state.chat = SimpleNamespace(ainvoke=AsyncMock(return_value={
                "status": "clarify", "message": "补充现场", "checks": [], "missing_information": ["是什么现象？"],
            }))
            question = ('合成客户甲 13912345678 private@example.test Authorization: Bearer fake-bearer-token '
                        '密码="fake secret with spaces" https://example.test/?token=fake-url-password ' + "报表" * 100)
            with patch("app.api.retrieve_candidates", new_callable=AsyncMock, return_value=[chunk]):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline.test") as client:
                    response = await client.post("/ask", json={"question": question})
            self.assertEqual(response.status_code, 200)
            raw = events.read_text(encoding="utf-8")
            for value in ("合成客户甲", "13912345678", "private@example.test", "fake-bearer-token",
                          "fake secret with spaces", "fake-url-password"):
                self.assertNotIn(value, raw)
            row = json.loads(raw)
            self.assertEqual((row["status"], row["retrieval_profile"], row["highest_recall_score"]), ("clarify", "vector", .85))
            self.assertLessEqual(len(row["query_summary"]), 160)
            self.assertLessEqual(0, row["retrieval_ms"])
            self.assertLessEqual(row["retrieval_ms"], row["elapsed_ms"])

    async def test_telemetry_failure_does_not_interrupt_answer_and_errors_are_measured(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "events.jsonl"
            app = create_app()
            chunk = self.candidate()
            app.state.telemetry = EventLog(Path(directory) / "missing" / "events.jsonl")
            app.state.chat = SimpleNamespace(ainvoke=AsyncMock(return_value={
                "status": "answered", "message": "合成答复", "checks": [{"action": "核对仪表", "source_ids": [str(chunk.chunk_id)]}],
                "missing_information": [],
            }))
            with (patch("src.kb.telemetry.os.open", side_effect=PermissionError("synthetic")),
                  patch("app.api.retrieve_candidates", new_callable=AsyncMock, return_value=[chunk])):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline.test") as client:
                    self.assertEqual((await client.post("/ask", json={"question": "合成问题"})).status_code, 200)

            app.state.telemetry = EventLog(path)
            with patch("app.api.retrieve_candidates", new_callable=AsyncMock, side_effect=HTTPException(502)):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://offline.test") as client:
                    self.assertEqual((await client.post("/ask", json={"question": "合成问题"})).status_code, 502)
            row = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(row["status"], "error")
            self.assertGreaterEqual(row["retrieval_ms"], 0)

    @staticmethod
    def candidate():
        return Candidate(chunk_id=uuid4(), source_file="SYN.docx", case_id="SYN", title="Synthetic", section="正文",
                         block_start=1, block_end=1, text="核对仪表", cosine_distance=.15)


class GapReportTests(unittest.TestCase):
    def test_top_questions_and_latest_ocr_snapshot_per_source(self):
        entries = [
            {"event": "ask", "status": "clarify", "query_summary": "  核对 HTTP 413  "},
            {"event": "ask", "status": "insufficient_evidence", "query_summary": "核对 http 413"},
            {"event": "ask", "status": "insufficient_evidence", "query_summary": "另一个问题"},
            {"event": "ask", "status": "answered", "query_summary": "正常"},
            {"event": "auto_sync", "sources": [{"source": "one", "status": "synchronized", "ocr": {"low_confidence": 3}}]},
            {"event": "auto_sync", "sources": [{"source": "one", "status": "synchronized", "ocr": {"low_confidence": 1}},
                                               {"source": "two", "status": "synchronized", "ocr": {"low_confidence": 2}}]},
            {"event": "auto_sync", "sources": [{"source": "one", "status": "error", "ocr": {}}]},
        ]
        report = build_report([*(json.dumps(entry) for entry in entries), "partial{"], top=1)
        self.assertEqual(report["ask_counts"], {"answered": 1, "clarify": 1, "insufficient_evidence": 2})
        self.assertEqual(report["top_questions"], [{"question": "核对 HTTP 413", "total": 2,
                                                    "clarify": 1, "insufficient_evidence": 1}])
        self.assertEqual(report["ocr"]["low_confidence"], 3)
        self.assertEqual(report["ocr"]["by_source"], {"one": 1, "two": 2})
        self.assertEqual(report["invalid_lines"], 1)
