import unittest
from typing import get_args
from unittest.mock import AsyncMock, patch
from uuid import UUID

from httpx import ASGITransport, AsyncClient

from app import api


def candidate(number: int) -> api.Candidate:
    return api.Candidate(
        chunk_id=UUID(int=number), source_file="synthetic.docx", case_id="SYN-CHAR",
        title="Synthetic trace document", section="Checks", block_start=1, block_end=2,
        text="Inspect the demo indicator.", cosine_distance=number / 10,
    )


def answer(status: str, checks: list[dict] | None = None) -> dict:
    return {
        "status": status, "message": "Synthetic reply", "checks": checks or [],
        "missing_information": [] if status == "answered" else ["Demo detail"],
    }


class LegacyApiCharacterizationTests(unittest.IsolatedAsyncioTestCase):
    def test_legacy_enum_literals_are_frozen(self):
        self.assertEqual(get_args(api.Answer.model_fields["status"].annotation), (
            "answered", "clarify", "insufficient_evidence",
        ))

    async def test_known_deviation_vague_report_still_retains_three_questions(self):
        with patch.object(api, "retrieve_candidates", AsyncMock(return_value=[candidate(1)])), \
             patch.object(api.app.state, "chat", AsyncMock(), create=True):
            api.app.state.chat.ainvoke.return_value = answer("clarify")
            async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test.invalid") as client:
                response = await client.post("/ask", json={"question": "演示系统报表没有数据，怎么查？"})

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["status"], "clarify")
        self.assertEqual(len(body["missing_information"]), 3)
        for choice in ("整张空白", "部分缺数", "数值对不上"):
            self.assertIn(choice, body["missing_information"][-1])

    async def test_known_deviation_invalid_citation_still_returns_502_for_the_entire_answer(self):
        incorrect = answer("answered", [{"action": "Inspect the indicator", "source_ids": [str(UUID(int=9))]}])
        with patch.object(api, "retrieve_candidates", AsyncMock(return_value=[candidate(1)])), \
             patch.object(api.app.state, "chat", AsyncMock(), create=True), self.assertLogs(api.logger, "WARNING"):
            api.app.state.chat.ainvoke.return_value = incorrect
            async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test.invalid") as client:
                response = await client.post("/ask", json={"question": "Which test check applies?"})

        self.assertEqual(response.status_code, 502)
        detail = response.json()["detail"]
        self.assertEqual(detail["code"], "generation_unavailable")
        self.assertEqual([row["chunk_id"] for row in detail["candidates"]], [str(UUID(int=1))])
        self.assertNotIn("checks", detail)

    async def test_selected_source_and_context_keep_existing_order_and_limits(self):
        selected = api.Source.model_validate(candidate(9).model_dump())
        hits = [candidate(number) for number in (1, 2, 3)]
        history = ["A" * 350, "omit-b", "omit-c", "D" * 350, "follow up"]
        request = {"question": "Check the indicator", "context": history, "selected_source_id": str(selected.chunk_id)}
        valid = answer("answered", [{"action": "Inspect", "source_ids": [str(selected.chunk_id)]}])
        with patch.object(api, "retrieve_candidates", AsyncMock(return_value=hits)) as search, \
             patch.object(api, "get_source", AsyncMock(return_value=selected)), \
             patch.object(api.app.state, "chat", AsyncMock(), create=True):
            api.app.state.chat.ainvoke.return_value = valid
            async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test.invalid") as client:
                response = await client.post("/ask", json=request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(search.await_args.args[1], "\n".join(["A" * 300, "D" * 300, "follow up", request["question"]]))
        self.assertEqual(response.json()["status"], "answered")
        self.assertEqual([row["chunk_id"] for row in response.json()["candidates"]],
                         [str(selected.chunk_id), str(hits[0].chunk_id), str(hits[1].chunk_id)])

    async def test_no_evidence_preserves_status_and_empty_candidates(self):
        with patch.object(api, "retrieve_candidates", AsyncMock(return_value=[])):
            async with AsyncClient(transport=ASGITransport(app=api.app), base_url="http://test.invalid") as client:
                response = await client.post("/ask", json={"question": "Where is the synthetic alpha label?"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "insufficient_evidence")
        self.assertEqual(response.json()["checks"], [])
        self.assertEqual(response.json()["candidates"], [])


if __name__ == "__main__":
    unittest.main()
