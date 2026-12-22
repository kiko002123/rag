import unittest
from tools.diagnose.deepseek_remote import qwen_config
from app.pilot_config import CONFIG


class VectorConfig(unittest.TestCase):
    def test_b11_budget_does_not_mutate_pilot(self):
        from tools.diagnose.b11 import TrialChat
        from src.kb.providers.deepseek import request_body
        messages = [("system","rules"),("human","synthetic")]
        before = request_body(messages,"test")
        request = TrialChat(None,"test").body(messages)
        self.assertEqual(request["max_tokens"],CONFIG["deepseek_trial"]["b11_max_tokens"])
        self.assertEqual(before,request_body(messages,"test"))
        self.assertTrue(request["messages"][0]["content"].startswith(before["messages"][0]["content"]))
        self.assertEqual(request["messages"][1],before["messages"][1])

    def test_restricted_source_has_only_independent_exact_checks(self):
        from app.api import observation_options
        from src.kb.enrich import PRIVILEGED_REPLY
        safe = "核对合成报表日期"
        self.assertEqual(observation_options(safe+"\n"+PRIVILEGED_REPLY), [safe])
        self.assertEqual(observation_options(PRIVILEGED_REPLY), [])
        self.assertEqual(observation_options("修改数据库"), [])

    def test_binding_only_from_new_settings(self):
        lines = ["EMBEDDING_API_KEY=placeholder", "AI_EMBEDDING_DIMENSIONS=512",
                 "AI_EMBEDDING_MODEL=qwen3.7-text-embedding",
                 "RAG_EMBEDDING_BASE_URL=https://example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"]
        self.assertEqual(qwen_config(lines)[2], CONFIG["embedding"]["model"])
        for bad in [lines[:-1], lines + lines[:1], [x.replace("512", "768") for x in lines],
                    [x.replace("aliyuncs.com", "example.org") for x in lines],
                    [x.replace("qwen3.7-text-embedding", "text-embedding-v4") for x in lines]]:
            with self.assertRaises(ValueError):
                qwen_config(bad)
