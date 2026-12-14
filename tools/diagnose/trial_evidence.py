"""Browser contract evidence only. Scripted provider replies, no external calls or live credentials."""
import json
import subprocess
from pathlib import Path

import httpx
from pydantic import SecretStr

from tools.diagnose.llm import BASE_URL, generation, isolate
from tools.diagnose.run import serve


def completion(payload):
    return httpx.Response(200, json={
        "id": "synthetic", "object": "chat.completion", "created": 1, "model": "synthetic",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}}],
    })


def scripted():
    count = 0

    def handle(request):
        nonlocal count
        count += 1
        if count == 1:
            return httpx.Response(503, json={"error": {"message": "synthetic failure"}})
        payload = json.loads(request.content)
        assert payload["response_format"]["type"] == "json_schema"
        data = json.loads(payload["messages"][-1]["content"].split("\n", 2)[1])
        if data["question"] == "报表没数据，怎么查？":
            return completion({"status": "clarify", "message": "整张空白和少了几行，排查方向会不同。",
                               "checks": [], "missing_information": ["你看到的是哪一种？"]})
        assert data["earlier_user_messages"] == ["报表没数据，怎么查？"]
        assert data["question"] == "星桥日报，昨天，整张空白"
        action = "查看星桥日报日历标记和汇总任务记录"
        match = next(row for row in data["sources"] if action in row["text"])
        return completion({"status": "answered", "message": "你说的是昨天的星桥日报，整张都空白。",
                           "checks": [{"action": action, "source_ids": [match["id"]]}], "missing_information": []})

    return generation(BASE_URL, SecretStr("synthetic-placeholder"), transport=httpx.MockTransport(handle))


def inspect_page(url):
    subprocess.run(["node", str(Path(__file__).with_name("trial_evidence.cjs")), url], check=True, timeout=90)
    return 0


if __name__ == "__main__":
    isolate()
    raise SystemExit(serve(False, chat_session=scripted, label="离线联调 · 模拟生成 · 未连接百炼",
                           inspect_page=inspect_page))
