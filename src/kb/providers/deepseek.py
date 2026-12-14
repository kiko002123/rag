"""Same JSON protocol for approved deployments and the synthetic SSH transport."""
import json

import httpx

from app.pilot_config import CONFIG
from src.kb.answer_trace import InvalidGeneration, record
from src.kb.domain import ProviderUnavailable

FORMAT = """
仅输出一个 json 对象。所有字段都要填写，用中文和同事对话，避免把同一内容在说明与问题中重复。
结构示例 {"status":"clarify","message":"一句简短的说明","checks":[],"missing_information":["一个能分清情况的问题？"]}
核对动作格式 {"action":"取自证据的核对动作","source_ids":["原样复制的来源编号"]}。
只有追问时才需要提出问题，明确的改口优先于早先表述。资料不相关时用 insufficient_evidence，不列无关动作。
"""


def request_body(messages, model):
    (role, instructions), (user, question) = messages
    if (role, user) != ("system", "human"):
        raise ValueError("unexpected roles")
    return {"model": model, "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"}, "temperature": CONFIG["chat"]["temperature"],
            "max_tokens": CONFIG["chat"]["max_tokens"],
            "messages": [{"role": "system", "content": instructions + FORMAT},
                         {"role": "user", "content": question}]}


def parse_content(content, finish):
    if finish != "stop":
        record("response", "incomplete")
        raise InvalidGeneration("Incomplete generation")
    try:
        data = json.loads(content)
    except (ValueError, TypeError):
        record("response", "invalid_json")
        raise InvalidGeneration("Invalid JSON") from None
    if not isinstance(data, dict):
        record("response", "invalid_object")
        raise InvalidGeneration("Invalid structure")
    return data


class DeepSeekProvider:
    def __init__(self, settings, *, transport=None):
        self.settings = settings
        self.transport = transport
        self.model = settings.chat_model

    async def ainvoke(self, messages):
        expected = CONFIG["deepseek_trial"]["approved_base_url"]
        if (not self.settings.dialogue_cloud_approved or self.model != CONFIG["chat"]["model"]
                or str(self.settings.chat_base_url).rstrip("/") != expected):
            raise ProviderUnavailable("DeepSeek generation is not enabled for this environment")
        try:
            key = self.settings.chat_api_key.get_secret_value()
            async with httpx.AsyncClient(follow_redirects=False, trust_env=False, transport=self.transport,
                                         timeout=self.settings.timeout_seconds) as client:
                response = await client.post(expected + "/chat/completions",
                                             headers={"Authorization": "Bearer " + key},
                                             json=request_body(messages, self.model))
                response.raise_for_status()
                choice = response.json()["choices"][0]
                content = choice["message"]["content"]
                if not isinstance(content, str) or key in content:
                    raise InvalidGeneration("Unusable generation")
                return parse_content(content, choice["finish_reason"])
        except (httpx.HTTPError, ValueError, TypeError, KeyError, IndexError):
            raise ProviderUnavailable("DeepSeek response unavailable") from None
