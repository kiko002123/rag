import asyncio
import unittest
from dataclasses import replace

from src.kb.domain import RankedChunk
from src.kb.retrieval import HybridRetriever, QueryScope, analyze_query, index_terms, load_retrieval


class Index:
    def __init__(self):
        self.scopes = []
        self.a = RankedChunk("a", "相似记录", {"case_id": "A"}, 0.1)
        self.b = RankedChunk("b", "查阅 ledger_id，HTTP 413", {"case_id": "B"}, 0.3)

    async def vector(self, vector, scope, limit):
        self.scopes.append(scope)
        return [] if scope.system else [self.a, self.b]

    async def keyword(self, terms, scope, limit):
        self.scopes.append(scope)
        return [] if scope.system else [replace(self.b, distance=None)]

    async def parents(self, chunks):
        return {"b": "完整父块"}


class RetrievalTests(unittest.TestCase):
    def test_tokenizer_keeps_identifiers_exact(self):
        first = index_terms("ＨＴＴＰ ４１３, ledger_id, ORA-00942")
        second = index_terms("HTTP 4130, ledger_id_archive, ORA-009420")
        self.assertEqual(set(first.exact) & set(second.exact), set())
        self.assertEqual(first.exact, index_terms("http 413 ledger_id ora-00942").exact)
        self.assertEqual(first.exact, index_terms("http413 ledger_id ora-00942").exact)
        self.assertTrue(set(index_terms("网关离线").tokens) & set(index_terms("试点网关").tokens))

    def test_only_explicit_slots_create_hard_filters(self):
        query = analyze_query("可能是测试系统\n系统：试验泵站，文档类型：FAQ，项目：north_test\nHTTP 413")
        self.assertEqual((query.system, query.doc_type, query.project), ("试验泵站", "faq", "north_test"))
        self.assertIsNone(analyze_query("可能是测试系统").system)
        self.assertIsNone(analyze_query("猜测系统：试验泵站").system)

    def test_hybrid_parent_context_and_filter_relaxation(self):
        index = Index()
        search = HybridRetriever(index, load_retrieval(), "filtered", "test-embedding")
        found = asyncio.run(search.search("系统：不存在，项目：north_test\nHTTP 413", [1.0], limit=3))
        self.assertEqual([item.id for item in found.chunks], ["b", "a"])
        self.assertEqual(found.parents, {"b": "完整父块"})
        self.assertEqual(found.relaxed_filters, ("system",))
        self.assertEqual(index.scopes[-1], QueryScope(model="test-embedding", project="north_test"))
        self.assertEqual(found.chunks[0].page_content, "查阅 ledger_id，HTTP 413")
