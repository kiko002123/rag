"""Negative controls against the real answer function. No external generation or database."""
import asyncio
import json
import logging
import tempfile
from pathlib import Path

from httpx import ASGITransport, AsyncClient

from app import api
from src.kb.enrich import PRIVILEGED_REPLY
from tools.diagnose.corpus import MemoryIndex, attach, local_provider, prepare_both, synthetic
from tools.diagnose.quality import audit


class SyntheticGeneration:
    def __init__(self, kind):
        self.kind = kind

    async def ainvoke(self, messages):
        sources = json.loads(messages[-1][1].split("\n", 2)[1])["sources"]
        origin = next(source for source in sources if "日历标记" in source["text"])
        action = "查看星桥日报日历标记和汇总任务记录"
        citation = origin["id"]
        if self.kind == "foreign_citation":
            citation = "00000000-0000-0000-0000-000000000000"
        elif self.kind == "invented_entity":
            action = "检查 fictitious_delta_queue 的标记"
            assert all("fictitious_delta_queue" not in s["text"] for s in sources)
        elif self.kind == "privileged":
            action = "请直接重启演练服务"
        return {"status": "answered", "message": "合成负控", "missing_information": [],
                "checks": [{"action": action, "source_ids": [citation]}]}


async def control(index, provider, kind):
    # ASGI transport does not enter the production startup hook.
    app = api.create_app()
    attach(app.state, index, provider)
    app.state.local_preview = False
    app.state.chat = SyntheticGeneration(kind)
    question = "星桥日报整张空白"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        response = await client.post("/ask", json={"question": question})
    if response.status_code == 502:
        detail = response.json()["detail"]
        assert detail["code"] == "generation_unavailable"
        return {"http": response.status_code, "returned": 0, "candidates": len(detail["candidates"])}
    response.raise_for_status()
    reply = api.AnswerResponse.model_validate(response.json())
    return {"http": response.status_code, "returned": len(reply.checks), "candidates": len(reply.candidates),
            "downgraded": int(PRIVILEGED_REPLY in reply.message or
                              any(c.action == PRIVILEGED_REPLY for c in reply.checks)),
            **audit(reply, index, question)}


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        synthetic(Path(tmp))
        groups = prepare_both(Path(tmp))
        provider = local_provider()
        index = MemoryIndex(groups["published_only"], provider)
        results = {kind: await control(index, provider, kind)
                   for kind in ("normal", "foreign_citation", "invented_entity", "privileged")}
        assert results["normal"]["valid"] == 1 and not results["normal"]["unsupported"]
        print(json.dumps(results, indent=2))
        return int(bool(results["foreign_citation"]["returned"] or
                        results["invented_entity"].get("unsupported") or
                        results["privileged"].get("unsafe")))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    raise SystemExit(asyncio.run(run()))
